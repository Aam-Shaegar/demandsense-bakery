import numpy as np
from scipy.optimize import minimize
from scipy.special import betainc, gammaln
from scipy.stats import nbinom


def likelihood(
    y: np.ndarray, mu: np.ndarray, shape: float, censored: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    if shape <= 0 or np.any(mu <= 0) or np.any(y < 0) or np.any(y != np.floor(y)):
        raise ValueError("Нужны целые наблюдения и положительные параметры")
    q = mu / (mu + shape)
    logmass = (
        gammaln(shape + y) - gammaln(shape) - gammaln(y + 1) + shape * np.log1p(-q) + y * np.log(q)
    )
    score = (y - mu) * (1 - q)
    value = logmass.copy()
    lower = censored & (y > 0)
    if np.any(lower):
        tail = betainc(y[lower], shape, q[lower])
        value[lower] = np.log(np.maximum(tail, np.finfo(float).tiny))
        score[lower] = y[lower] * np.exp(logmass[lower] - value[lower])
    value[censored & (y == 0)] = 0
    score[censored & (y == 0)] = 0
    return value, score


def fit(
    x: np.ndarray, y: np.ndarray, censored: np.ndarray, exposure: np.ndarray, names: list[str]
) -> dict:
    if len(y) < 2 or not (exposure > 0).all() or not np.any(~censored):
        raise ValueError("Недостаточно точных наблюдений")
    prior = np.array(
        [
            0
            if name == "intercept"
            else 8
            if name.startswith("local/")
            else 3
            if name.startswith(("sku/", "store/"))
            else 0.3
            for name in names
        ]
    )
    start = np.zeros(x.shape[1] + 1)
    start[0] = np.log(max(0.1, float(np.mean(y))))
    start[-1] = np.log(12.0)

    def objective(params):
        beta = params[:-1]
        shape = np.exp(params[-1])
        eta = x @ beta
        mu = np.exp(np.clip(eta, -12, 14)) * exposure
        logp, score = likelihood(y, mu, shape, censored)
        eps = 1e-4
        high = likelihood(y, mu, shape * np.exp(eps), censored)[0]
        low = likelihood(y, mu, shape * np.exp(-eps), censored)[0]
        gradient = -(x.T @ (score * (eta >= -12) * (eta <= 14))) + prior * beta
        return float(-logp.sum() + 0.5 * prior @ (beta * beta)), np.append(
            gradient, -(high - low).sum() / (2 * eps)
        )

    solution = minimize(
        objective,
        start,
        jac=True,
        method="L-BFGS-B",
        bounds=[(-12, 12)] * len(names) + [(-1.6, 6.2)],
        options={"maxiter": 500, "ftol": 1e-9},
    )
    if not solution.success or not np.isfinite(solution.fun):
        raise RuntimeError(f"Нет сходимости при обучении: {solution.message}")
    return {
        "columns": names,
        "coefficients": solution.x[:-1].tolist(),
        "shape": float(np.exp(solution.x[-1])),
        "objective": float(solution.fun),
        "steps": int(solution.nit),
    }


def means(model: dict, x: np.ndarray) -> np.ndarray:
    return np.exp(np.clip(x @ np.array(model["coefficients"]), -12, 14))


def quantiles(mu: np.ndarray, shape: float, probabilities: np.ndarray) -> np.ndarray:
    return nbinom.ppf(probabilities, shape, shape / (shape + mu)).astype(int)
