"""The scan that keeps keys and personal details out of the repository (scripts/secret_scan.py)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import secret_scan  # noqa: E402

URI = "otpauth" + "://totp/ZILLERS:owner?secret="          # joined here so that this file is not a finding itself


def kinds(line):
    return [what.split(":")[0].split(" ")[0] for _, _, what in secret_scan.scan_content(line, "some/file.py")]


class OneTimePasswordLinks(unittest.TestCase):
    def test_a_real_key_is_found(self):
        self.assertEqual(kinds(f'uri = "{URI}JBSWY3DPEHPK3PXP&issuer=Z"'), ["otpauth_uri"])

    def test_a_short_key_is_found(self):
        self.assertEqual(kinds(f'uri = "{URI}JBSWY3DP"'), ["otpauth_uri"])

    def test_a_real_key_after_a_template_is_found(self):
        self.assertEqual(kinds(f'a = "{URI}{{key}}"; b = "{URI}JBSWY3DPEHPK3PXP"'), ["otpauth_uri"])

    def test_a_template_is_not_a_key(self):
        for blank in ("{secret}", "{user.secret}&issuer={name}", "<secret>", "${SECRET}", "%s"):
            self.assertEqual(kinds(f'uri = f"{URI}{blank}"'), [], blank)


class Emails(unittest.TestCase):
    def test_reserved_test_addresses_pass(self):
        self.assertEqual(kinds("owner@example.test"), [])

    def test_a_real_looking_address_is_found(self):
        for domain in ("gmail" + ".com", "test.example" + ".org", "latest" + ".in"):
            self.assertEqual(kinds("someone@" + domain), ["email"], domain)


if __name__ == "__main__":
    unittest.main()
