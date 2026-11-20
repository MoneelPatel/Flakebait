"""Statistics for RQ3/RQ4 (README "Evaluation"): mixed-effects logistic regression with a random intercept per
instance, and percentile confidence intervals from a cluster bootstrap over instances. numpy only.

glmm(y, X, groups) fits  logit P(y=1) = X b + u_g,  u_g ~ N(0, s^2)  by maximum marginal likelihood, integrating
u_g with Gauss-Hermite quadrature (Q nodes; one random effect, so quadrature is exact enough and cheap). With 28
instances and rare outcomes, cells with 0 or all events separate perfectly and the MLE diverges (b, and s when
outcomes are nearly constant within instances), so weak penalties keep estimates finite: N(0, PRIOR_SD^2) on the
fixed effects (Gelman et al. 2008's weakly informative prior), N(0, INTERCEPT_SD^2) on the intercept, and a
half-normal(SIGMA_SD) on s. Estimates are therefore posterior modes under these priors. Standard errors come from the numerical Hessian of the penalized
log-likelihood; Wald 95% CIs are reported as odds ratios.
"""
import math

import numpy as np

Q = 20
PRIOR_SD = 2.5
INTERCEPT_SD = 5.0
SIGMA_SD = 2.5
_NODES, _WEIGHTS = np.polynomial.hermite.hermgauss(Q)


def _negll(theta: np.ndarray, y: np.ndarray, X: np.ndarray, gidx: list[np.ndarray]) -> float:
    k = X.shape[1]
    b, log_s = theta[:k], theta[k]
    s = math.exp(log_s)
    eta = X @ b
    total = 0.0
    u = math.sqrt(2) * s * _NODES                        # quadrature points for u ~ N(0, s^2)
    for idx in gidx:
        e = eta[idx][:, None] + u[None, :]               # (n_g, Q)
        ll = np.sum(y[idx][:, None] * e - np.logaddexp(0, e), axis=0)
        m = ll.max()
        total += m + math.log(np.sum(_WEIGHTS * np.exp(ll - m)) / math.sqrt(math.pi))
    penalty = (np.sum(b[1:] ** 2) / (2 * PRIOR_SD ** 2) + b[0] ** 2 / (2 * INTERCEPT_SD ** 2)
               + s ** 2 / (2 * SIGMA_SD ** 2) - log_s)   # half-normal on s, with the Jacobian of log s
    return -total + penalty


def _grad(f, x: np.ndarray, h: float = 1e-5) -> np.ndarray:
    g = np.zeros_like(x)
    for i in range(len(x)):
        e = np.zeros_like(x)
        e[i] = h
        g[i] = (f(x + e) - f(x - e)) / (2 * h)
    return g


def _hessian(f, x: np.ndarray, h: float = 1e-4) -> np.ndarray:
    n = len(x)
    H = np.zeros((n, n))
    for i in range(n):
        e = np.zeros(n)
        e[i] = h
        H[i] = (_grad(f, x + e) - _grad(f, x - e)) / (2 * h)
    return (H + H.T) / 2


def _bfgs(f, x0: np.ndarray, iters: int = 300, tol: float = 1e-6) -> np.ndarray:
    x, n = x0.astype(float), len(x0)
    B = np.eye(n)
    g = _grad(f, x)
    fx = f(x)
    for _ in range(iters):
        p = -B @ g
        t = 1.0
        while t > 1e-10:                               # backtracking (Armijo)
            fn = f(x + t * p)
            if fn <= fx + 1e-4 * t * g @ p:
                break
            t /= 2
        s = t * p
        x_new = x + s
        g_new = _grad(f, x_new)
        yv = g_new - g
        if abs(fx - fn) < tol and np.linalg.norm(g_new) < 1e-3:
            return x_new
        sy = s @ yv
        if sy > 1e-10:
            rho = 1 / sy
            I = np.eye(n)
            B = (I - rho * np.outer(s, yv)) @ B @ (I - rho * np.outer(yv, s)) + rho * np.outer(s, s)
        x, g, fx = x_new, g_new, fn
    return x


def glmm(y, X, groups, names: list[str]) -> dict:
    """Random-intercept logistic regression. X must include an intercept column first. Returns odds ratios."""
    y, X = np.asarray(y, float), np.asarray(X, float)
    labels = sorted(set(groups))
    gidx = [np.array([i for i, g in enumerate(groups) if g == lab]) for lab in labels]
    f = lambda th: _negll(th, y, X, gidx)
    theta = _bfgs(f, np.zeros(X.shape[1] + 1))
    H = _hessian(f, theta)
    try:
        cov = np.linalg.inv(H)
        se = np.sqrt(np.clip(np.diag(cov), 0, None))
    except np.linalg.LinAlgError:
        se = np.full(len(theta), float("nan"))
    k = X.shape[1]
    rows = []
    for i, name in enumerate(names):
        b, s = theta[i], se[i]
        rows.append({"term": name, "log_odds": b, "se": s, "or": math.exp(b),
                     "or_lo": math.exp(b - 1.96 * s), "or_hi": math.exp(b + 1.96 * s),
                     "p": 2 * (1 - _phi(abs(b / s))) if s > 0 else float("nan")})
    return {"terms": rows, "sigma_instance": math.exp(theta[k]), "n": len(y), "groups": len(labels),
            "neg_loglik": f(theta)}


def _phi(z: float) -> float:
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def design(rows: list[dict], factor: str, levels: list[str]) -> tuple[np.ndarray, list[str]]:
    """Intercept + treatment-coded dummies of one factor (first level is the reference)."""
    X = [[1.0] + [1.0 if r[factor] == lev else 0.0 for lev in levels[1:]] for r in rows]
    return np.array(X), ["(intercept: " + levels[0] + ")"] + [f"{factor}={lev}" for lev in levels[1:]]


def cluster_bootstrap(rows: list[dict], cluster: str, stat, reps: int = 2000, seed: int = 0) -> tuple:
    """Percentile 95% CI of stat(rows), resampling clusters (instances) with replacement."""
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r[cluster], []).append(r)
    keys = sorted(by)
    if not keys:
        return (float("nan"),) * 3
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(reps):
        sample = [r for k in rng.choice(keys, len(keys)) for r in by[k]]
        v = stat(sample)
        if v is not None and not math.isnan(v):
            vals.append(v)
    point = stat(rows)
    if not vals:
        return point, float("nan"), float("nan")
    return point, float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))


def rate(pred):
    """stat for cluster_bootstrap: share of rows where pred(row) is true (None for an empty sample)."""
    def f(rows):
        return sum(bool(pred(r)) for r in rows) / len(rows) if rows else None
    return f
