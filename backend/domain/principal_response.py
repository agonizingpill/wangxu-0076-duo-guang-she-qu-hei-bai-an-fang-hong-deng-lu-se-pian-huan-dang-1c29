"""Fit black-and-white paper fog with selectable, versioned model families."""
from hashlib import sha256
import json

import numpy as np
from sklearn.decomposition import PCA
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler

from core.errors import DomainError

READY_FOG = .05
MIN_TRAINING = 24


def fingerprint(rows):
    return sha256(json.dumps(rows,sort_keys=True,default=str).encode()).hexdigest()


def doses(row):
    return [float(row[name]*row["minutes"]) for name in ("blue","green","red")]


def fit(history,method):
    """Fit one model family on the supplied reference rows.

    ``principal_component`` keeps the original two-component projection;
    ``direct_dose`` regresses fog straight on the three integrated channel
    doses. Both are standardized and share the same ridge penalty so the
    blind comparison only differs in the feature representation.
    """
    if len(history) < MIN_TRAINING:
        raise DomainError(409,"Photometric calibration requires 24 prior checks in the same paper class")
    x=np.asarray([doses(row) for row in history],dtype=float)
    target=np.asarray([float(row["measured_fog"]) for row in history],dtype=float)
    scale=StandardScaler().fit(x)
    standardized=scale.transform(x)
    if np.linalg.matrix_rank(standardized)<2:
        raise DomainError(409,"Calibration must vary in at least two independent light directions")
    details={}
    if method=="principal_component":
        reduction=PCA(n_components=2,svd_solver="full").fit(standardized)
        learned=reduction.transform(standardized)
        fit=Ridge(alpha=.25).fit(learned,target)
        training_projection=learned
        label="principal_component_regression"
        details["explained_variance_ratio"]=reduction.explained_variance_ratio_.round(7).tolist()

        def project(point):
            return reduction.transform(scale.transform([point]))
    elif method=="direct_dose":
        fit=Ridge(alpha=.25).fit(standardized,target)
        training_projection=standardized
        label="direct_dose_ridge"

        def project(point):
            return scale.transform([point])
    else:
        raise DomainError(422,"Unknown fog model method")
    rmse=float(np.sqrt(np.mean((fit.predict(training_projection)-target)**2)))

    def predict(point):
        return max(0.0,float(fit.predict(project(np.asarray(point,dtype=float)))[0]))

    return {"label":label,"predict":predict,"rmse":rmse,"details":details,
            "minimum":x.min(axis=0),"maximum":x.max(axis=0)}


def finding(expected,rmse,threshold=READY_FOG):
    return "ready" if expected+rmse<=threshold else "hold"


def assess_with(history,reported,method,threshold=READY_FOG):
    """Score one production reading and refuse extrapolation beyond calibration."""
    model=fit(history,method)
    point=np.asarray(doses(reported),dtype=float)
    if np.any(point<model["minimum"]) or np.any(point>model["maximum"]):
        raise DomainError(409,"Integrated lamp readings exceed this paper class's calibration range")
    expected=model["predict"](point)
    return {"method":model["label"],"sample_count":len(history),"training_sha256":fingerprint(history),
            **model["details"],"training_rmse":round(model["rmse"],7),"predicted_fog":round(expected,6),
            "finding":finding(expected,model["rmse"],threshold)}


def predict_holdout(history,rows,method,threshold=READY_FOG):
    """Predict blind holdout strips without consulting their measured fog."""
    model=fit(history,method)
    predictions=[]
    for row in rows:
        expected=model["predict"](doses(row))
        predictions.append((expected,finding(expected,model["rmse"],threshold)))
    return predictions
