from sklearn.ensemble import IsolationForest

def train_isolation_forest(X, n_estimators=100, contamination="auto", random_state=42):
    """Train and return an IsolationForest model.

    Args:
        X (pandas.DataFrame or np.ndarray): Feature matrix.
        n_estimators (int): Number of base estimators.
        contamination (str|float): Expected proportion of outliers.
        random_state (int): Seed for reproducibility.
    Returns:
        IsolationForest: Fitted model.
    """
    model = IsolationForest(
        n_estimators=n_estimators,
        contamination=contamination,
        random_state=random_state,
    )
    model.fit(X)
    return model
