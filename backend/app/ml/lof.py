from sklearn.neighbors import LocalOutlierFactor

def train_lof(X, n_neighbors=20, contamination='auto'):
    """Train a LocalOutlierFactor model.

    Returns the fitted LOF model (note: LOF is unsupervised and does not have a predict method for new data; we use fit_predict).
    """
    lof = LocalOutlierFactor(n_neighbors=n_neighbors, contamination=contamination)
    # fit_predict returns -1 for outliers, 1 for inliers
    lof.fit(X)
    return lof
