// Zien Quant native kernels: hot loops behind a plain C ABI, loaded with ctypes.
// The Python implementations in india_terminal/native.py are the source of truth and the
// fallback; india_terminal/test_native_kernels.py checks parity. No allocation is returned to Python.
#include <cmath>
#include <cstdint>
#include <cstring>
#include <vector>
#include <algorithm>

#if defined(_WIN32)
#define ZQ_API extern "C" __declspec(dllexport)
#else
#define ZQ_API extern "C" __attribute__((visibility("default")))
#endif

namespace {
// splitmix64: tiny, fast, identical sequence in the Python fallback.
struct Rng {
    uint64_t s;
    explicit Rng(uint64_t seed) : s(seed) {}
    uint64_t next() {
        uint64_t z = (s += 0x9E3779B97F4A7C15ULL);
        z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
        z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
        return z ^ (z >> 31);
    }
    // Uniform integer in [0, bound) by modulo (bias is negligible for bound << 2^64,
    // and matches the Python fallback exactly).
    uint64_t below(uint64_t bound) { return next() % bound; }
};

// numpy.percentile (linear) at 5, 50 and 95 percent. Reorders `v`.
void percentiles(std::vector<double>& v, double* out) {
    const size_t n = v.size();
    size_t from = 0;
    for (double q : {0.05, 0.5, 0.95}) {
        const double at = static_cast<double>(n - 1) * q;
        const size_t k = static_cast<size_t>(at);
        const double t = at - static_cast<double>(k);
        std::nth_element(v.begin() + from, v.begin() + k, v.end());
        const double a = v[k], b = k + 1 < n ? *std::min_element(v.begin() + k + 1, v.end()) : a;
        *out++ = t < 0.5 ? a + (b - a) * t : b - (b - a) * (1.0 - t);
        from = k;
    }
}
}  // namespace

ZQ_API int zq_version() { return 4; }

// Permutation test for a vote vector: shuffle votes against fixed forward returns and
// count shuffles whose summed edge is >= real_sum.
ZQ_API int zq_perm_edge(const double* votes, const double* fwd, int n, int trials, uint64_t seed, double real_sum) {
    if (n <= 0 || trials <= 0) return 0;
    std::vector<double> pool(votes, votes + n);
    Rng rng(seed);
    int beat = 0;
    for (int t = 0; t < trials; ++t) {
        for (int i = n - 1; i > 0; --i) {
            int j = static_cast<int>(rng.below(static_cast<uint64_t>(i) + 1));
            std::swap(pool[i], pool[j]);
        }
        double s = 0.0;
        for (int i = 0; i < n; ++i) s += pool[i] * fwd[i];
        if (s >= real_sum - 1e-12) ++beat;
    }
    return beat;
}

// Random timing at equal exposure: pick k of n bar returns without replacement
// (partial Fisher-Yates) and count draws whose sum is >= real_sum.
ZQ_API int zq_random_timing(const double* lr, int n, int k, int trials, uint64_t seed, double real_sum) {
    if (n <= 0 || k <= 0 || k > n || trials <= 0) return 0;
    std::vector<double> pool(lr, lr + n);
    Rng rng(seed);
    int beat = 0;
    for (int t = 0; t < trials; ++t) {
        double s = 0.0;
        for (int i = 0; i < k; ++i) {
            int j = i + static_cast<int>(rng.below(static_cast<uint64_t>(n - i)));
            std::swap(pool[i], pool[j]);
            s += pool[i];
        }
        if (s >= real_sum - 1e-12) ++beat;
    }
    return beat;
}

// Stationary bootstrap of simple returns: `paths` paths of `horizon` steps.
// Writes each path's final return and maximum drawdown (<= 0).
ZQ_API void zq_bootstrap(const double* r, int n, int horizon, int paths, uint64_t seed,
                         double* out_ret, double* out_mdd) {
    if (n <= 0) return;
    Rng rng(seed);
    for (int p = 0; p < paths; ++p) {
        double eq = 1.0, peak = 1.0, mdd = 0.0;
        for (int h = 0; h < horizon; ++h) {
            eq *= 1.0 + r[rng.below(static_cast<uint64_t>(n))];
            if (eq > peak) peak = eq;
            double dd = eq / peak - 1.0;
            if (dd < mdd) mdd = dd;
        }
        out_ret[p] = eq - 1.0;
        out_mdd[p] = mdd;
    }
}

// Shuffle the order of trade returns and record each path's max drawdown.
ZQ_API void zq_trade_shuffle_mdd(const double* trades, int n, int paths, uint64_t seed, double* out_mdd) {
    if (n <= 0) return;
    std::vector<double> pool(trades, trades + n);
    Rng rng(seed);
    for (int p = 0; p < paths; ++p) {
        for (int i = n - 1; i > 0; --i) {
            int j = static_cast<int>(rng.below(static_cast<uint64_t>(i) + 1));
            std::swap(pool[i], pool[j]);
        }
        double eq = 1.0, peak = 1.0, mdd = 0.0;
        for (int i = 0; i < n; ++i) {
            eq *= 1.0 + pool[i];
            if (eq > peak) peak = eq;
            double dd = eq / peak - 1.0;
            if (dd < mdd) mdd = dd;
        }
        out_mdd[p] = mdd;
    }
}

// Portfolio paths from `daily` returns (one row of `paths` returns per day). A managed portfolio cuts its exposure
// linearly from 1 to `floor` while its drawdown goes from `start` to `end`, and to `crisis` beyond; the rest earns `rf`
// a day. Writes each path's final value and worst drawdown, and the 5th, 50th and 95th percentile value on day 0 and
// every `every`-th day after it.
ZQ_API void zq_nav_paths(const double* daily, int days, int paths, int managed, double rf, double start, double end,
                         double floor, double crisis, int every, double* nav, double* worst, double* fan) {
    if (days < 0 || paths <= 0 || every <= 0) return;
    std::vector<double> peak(paths, 1.0), sorted(paths);
    std::fill(nav, nav + paths, 1.0);
    std::fill(worst, worst + paths, 0.0);
    for (int i = 0; i < 3; ++i) *fan++ = 1.0;
    for (int d = 1; d <= days; ++d, daily += paths) {
        for (int p = 0; p < paths; ++p) {
            double r = daily[p];
            if (managed) {
                const double dd = nav[p] / peak[p] - 1.0;
                const double share = dd > start ? 1.0 : dd >= end ? 1.0 - (1.0 - floor) * (dd - start) / (end - start) : crisis;
                r = share * r + (1.0 - share) * rf;
            }
            nav[p] *= 1.0 + r;
            peak[p] = std::max(peak[p], nav[p]);
            worst[p] = std::min(worst[p], nav[p] / peak[p] - 1.0);
        }
        if (d % every == 0) {
            std::copy(nav, nav + paths, sorted.begin());
            percentiles(sorted, fan);
            fan += 3;
        }
    }
}

// Hurst exponent by rescaled-range analysis over window sizes 8, 16, 32, ... <= n/2.
ZQ_API double zq_hurst_rs(const double* x, int n) {
    if (n < 32) return NAN;
    std::vector<double> lx, ly;
    for (int w = 8; w <= n / 2; w *= 2) {
        double rs_sum = 0.0;
        int count = 0;
        for (int start = 0; start + w <= n; start += w) {
            double mean = 0.0;
            for (int i = 0; i < w; ++i) mean += x[start + i];
            mean /= w;
            double cum = 0.0, lo = 0.0, hi = 0.0, ss = 0.0;
            for (int i = 0; i < w; ++i) {
                double d = x[start + i] - mean;
                cum += d;
                lo = std::min(lo, cum);
                hi = std::max(hi, cum);
                ss += d * d;
            }
            double sd = std::sqrt(ss / w);
            if (sd > 0) { rs_sum += (hi - lo) / sd; ++count; }
        }
        if (count > 0) { lx.push_back(std::log(static_cast<double>(w))); ly.push_back(std::log(rs_sum / count)); }
    }
    size_t m = lx.size();
    if (m < 2) return NAN;
    double mx = 0, my = 0;
    for (size_t i = 0; i < m; ++i) { mx += lx[i]; my += ly[i]; }
    mx /= m; my /= m;
    double sxy = 0, sxx = 0;
    for (size_t i = 0; i < m; ++i) { sxy += (lx[i] - mx) * (ly[i] - my); sxx += (lx[i] - mx) * (lx[i] - mx); }
    return sxx > 0 ? sxy / sxx : NAN;
}

// Gaussian negative log-likelihood of GARCH(1,1); variance seeded with the sample variance.
ZQ_API double zq_garch11_nll(const double* r, int n, double omega, double alpha, double beta) {
    if (n < 2 || omega <= 0 || alpha < 0 || beta < 0 || alpha + beta >= 1) return INFINITY;
    double mean = 0;
    for (int i = 0; i < n; ++i) mean += r[i];
    mean /= n;
    double var = 0;
    for (int i = 0; i < n; ++i) var += (r[i] - mean) * (r[i] - mean);
    var /= n;
    double h = var, nll = 0.0;
    const double log2pi = std::log(2.0 * 3.14159265358979323846);
    for (int i = 0; i < n; ++i) {
        double e = r[i] - mean;
        nll += 0.5 * (log2pi + std::log(h) + e * e / h);
        h = omega + alpha * e * e + beta * h;
    }
    return nll;
}
