//! The few codecs a broker login needs: base32 and base64 keys, and the one-time code of an authenticator app (RFC 6238).
use crate::{Error, Result};

/// Reads digits of `bits` bits each. `None` for a character outside the alphabet.
fn unpack(digits: impl Iterator<Item = Option<u32>>, bits: u32) -> Option<Vec<u8>> {
    let (mut held, mut count, mut out) = (0u32, 0, Vec::new());
    for digit in digits {
        held = (held << bits) | digit?;
        count += bits;
        if count >= 8 {
            count -= 8;
            out.push((held >> count) as u8);
            held &= (1 << count) - 1;
        }
    }
    Some(out)
}

fn base32(text: &str) -> Option<Vec<u8>> {
    let digit = |c: u8| match c {
        b'A'..=b'Z' => Some(u32::from(c - b'A')),
        b'2'..=b'7' => Some(u32::from(c - b'2') + 26),
        _ => None,
    };
    unpack(text.trim_end_matches('=').bytes().map(digit), 5)
}

/// Base64 with `-` and `_`, as in the parts of a web token.
pub fn base64url(text: &str) -> Option<Vec<u8>> {
    let digit = |c: u8| match c {
        b'A'..=b'Z' => Some(u32::from(c - b'A')),
        b'a'..=b'z' => Some(u32::from(c - b'a') + 26),
        b'0'..=b'9' => Some(u32::from(c - b'0') + 52),
        b'-' | b'+' => Some(62),
        b'_' | b'/' => Some(63),
        _ => None,
    };
    unpack(text.trim_end_matches('=').bytes().map(digit), 6)
}

fn sha1(message: &[u8]) -> [u8; 20] {
    let mut state = [0x6745_2301u32, 0xEFCD_AB89, 0x98BA_DCFE, 0x1032_5476, 0xC3D2_E1F0];
    let mut padded = message.to_vec();
    padded.push(0x80);
    padded.resize(padded.len().next_multiple_of(64) + if padded.len() % 64 > 56 { 64 } else { 0 }, 0);
    let end = padded.len() - 8;
    padded[end..].copy_from_slice(&(message.len() as u64 * 8).to_be_bytes());
    for block in padded.as_chunks::<64>().0 {
        let mut w = [0u32; 80];
        for (word, bytes) in w.iter_mut().zip(block.as_chunks().0) {
            *word = u32::from_be_bytes(*bytes);
        }
        for i in 16..80 {
            w[i] = (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1);
        }
        let [mut a, mut b, mut c, mut d, mut e] = state;
        for (i, word) in w.iter().enumerate() {
            let (f, k) = match i {
                0..20 => ((b & c) | (!b & d), 0x5A82_7999),
                20..40 => (b ^ c ^ d, 0x6ED9_EBA1),
                40..60 => ((b & c) | (b & d) | (c & d), 0x8F1B_BCDC),
                _ => (b ^ c ^ d, 0xCA62_C1D6u32),
            };
            let next = a.rotate_left(5).wrapping_add(f).wrapping_add(e).wrapping_add(k).wrapping_add(*word);
            (e, d, c, b, a) = (d, c, b.rotate_left(30), a, next);
        }
        for (s, v) in state.iter_mut().zip([a, b, c, d, e]) {
            *s = s.wrapping_add(v);
        }
    }
    let mut out = [0; 20];
    out.as_chunks_mut().0.iter_mut().zip(state).for_each(|(to, word)| *to = word.to_be_bytes());
    out
}

fn hmac_sha1(key: &[u8], message: &[u8]) -> [u8; 20] {
    let mut block = [0u8; 64];
    if key.len() > 64 {
        block[..20].copy_from_slice(&sha1(key));
    } else {
        block[..key.len()].copy_from_slice(key);
    }
    let keyed = |mask: u8, rest: &[u8]| sha1(&[&block.map(|b| b ^ mask)[..], rest].concat());
    keyed(0x5c, &keyed(0x36, message))
}

/// The six digits an authenticator app shows at Unix time `at`.
pub fn totp(secret: &str, at: f64) -> Result<String> {
    code(secret, at, 6)
}

fn code(secret: &str, at: f64, digits: u32) -> Result<String> {
    // The error must not repeat the secret.
    let key = base32(&secret.replace(' ', "").to_uppercase()).ok_or_else(|| Error("The TOTP secret is not base32".into()))?;
    let mac = hmac_sha1(&key, &((at / 30.0) as u64).to_be_bytes());
    let from = usize::from(mac[19] & 15);
    let number = u32::from_be_bytes([mac[from], mac[from + 1], mac[from + 2], mac[from + 3]]) & 0x7FFF_FFFF;
    Ok(format!("{:0width$}", number % 10u32.pow(digits), width = digits as usize))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hex(bytes: &[u8]) -> String {
        bytes.iter().map(|b| format!("{b:02x}")).collect()
    }

    #[test]
    fn hashes() {
        assert_eq!(hex(&sha1(b"abc")), "a9993e364706816aba3e25717850c26c9cd0d89d");
        assert_eq!(hex(&sha1(b"")), "da39a3ee5e6b4b0d3255bfef95601890afd80709");
        assert_eq!(hex(&sha1(&[b'a'; 1000])), "291e9a6c66994949b57ba5e650361e98fc36b1ba");
        for (length, digest) in
            [(55, "c1c8bbdc22796e28c0e15163d20899b65621d65a"), (56, "c2db330f6083854c99d4b5bfb6e8f29f201be699")]
        {
            assert_eq!(hex(&sha1(&vec![b'a'; length])), digest, "{length}");
        }
        assert_eq!(
            hex(&hmac_sha1(&[0xaa; 80], b"Test Using Larger Than Block-Size Key - Hash Key First")),
            "aa4ae5e15272d00e95705637ce8a3b55ed402112"
        );
    }

    #[test]
    fn one_time_codes() {
        let secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ";
        for (at, expected) in
            [(59.0, "94287082"), (1_111_111_109.0, "07081804"), (1_234_567_890.0, "89005924"), (2e10, "65353130")]
        {
            assert_eq!(code(secret, at, 8).unwrap(), expected);
        }
        assert_eq!(totp("gezd gnbv gy3t qojq gezd gnbv gy3t qojq", 59.0).unwrap(), "287082");
        assert!(!totp("not base32!", 59.0).unwrap_err().to_string().contains("not base32!"));
    }

    #[test]
    fn token_parts() {
        assert_eq!(base64url("eyJleHAiOjF9").unwrap(), br#"{"exp":1}"#);
        assert_eq!(base64url("_-8").unwrap(), [0xff, 0xef]);
        assert!(base64url("a.b").is_none());
    }
}
