"""Causal numerical kernels. Inputs are time × symbol; a row is available only after that close.

No access to the clock, storage, prompts, funding or performance gates.
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np
import pandas as pd

EPS=1e-12
# One set of coefficients for the original fixed baselines and their online challengers.
HMM_INITIAL=1/3
HMM_SD=(.7,1.7)
GARCH_BASE=(.02,.08,.90)


def high_prior(previous):
    return .04*(1-previous)+.92*previous


def divide(a,b):
    return np.divide(a,b,out=np.full(np.broadcast_shapes(np.shape(a),np.shape(b)),np.nan),
                     where=np.abs(b)>EPS)


def kalman(r, vol, adaptive=False):
    """Constant-velocity filter in log space. Q uses yesterday's volatility only."""
    y=np.asarray(r,float)
    out=np.full_like(y,np.nan)
    x=slope=p=q=u=0.
    seen=0
    for i,z in enumerate(y):
        if not np.isfinite(z):
            seen=0
            continue
        if not seen:
            x,slope,p,q,u=z,0.,.01,0.,.001
        seen+=1
        scale=vol[i-1] if i and np.isfinite(vol[i-1]) else .015
        scale=min(.25,max(.001,scale))
        noise=scale*scale if adaptive else .015**2
        a,b,c=p+2*q+u+.04*noise,q+u,u+.002*noise
        err=z-(x+slope)
        gain=a/(a+.0004)
        s=b/(a+.0004)
        x=x+slope+gain*err
        slope+=s*err
        p,q,u=(1-gain)*a,(1-gain)*b,c-s*b
        if seen>=12:
            out[i]=slope/scale
    return out


def variogram(log_price):
    """H = slope(log std, log lag). No factor of two on standard deviations."""
    a=np.asarray(log_price,float)
    h=np.full(len(a),np.nan)
    if len(a)<126:
        return h
    blocks=np.lib.stride_tricks.sliding_window_view(a,126)
    h[125:]=_variogram_windows(blocks)
    return h


def _variogram_windows(blocks):
    lags=np.arange(2,21)
    x=np.log(lags)
    x-=x.mean()
    deviations=np.array([(blocks[:,lag:]-blocks[:,:-lag]).std(1) for lag in lags])
    with np.errstate(divide="ignore",invalid="ignore"):
        return (x@np.log(np.where(deviations>EPS,deviations,np.nan)))/(x@x)


def scaling(returns):
    """R/S and first-order DFA from the same 126-return windows."""
    a=np.asarray(returns,dtype=float)
    rs,dfa=np.full_like(a,np.nan),np.full_like(a,np.nan)
    if len(a)<126:
        return rs,dfa
    blocks=np.lib.stride_tricks.sliding_window_view(a,126)
    rs[125:],dfa[125:]=_scale_windows(blocks)
    return rs,dfa


def _scale_windows(blocks):
    sizes=(8,16,32,63)
    profile=np.cumsum(blocks-blocks.mean(axis=1,keepdims=True),axis=1)
    rs_values,dfa_values=[],[]
    for n in sizes:
        shape=(len(blocks),126//n,n)
        sub=blocks[:,126%n:].reshape(shape)
        sub=sub-sub.mean(axis=-1,keepdims=True)
        traced=sub.cumsum(axis=-1)
        rs_values.append(divide(np.ptp(traced,axis=-1),sub.std(axis=-1)).mean(axis=-1))
        trace=profile[:,126%n:].reshape(shape)
        trace=trace-trace.mean(axis=-1,keepdims=True)
        t=np.arange(n)-(n-1)/2
        trend=(trace@t)[:,:,None]*t/(t@t)
        dfa_values.append(np.sqrt(np.mean((trace-trend)**2,axis=(1,2))))
    x=np.log(sizes)
    x-=x.mean()
    def calc(rows):
        z=np.asarray(rows)
        return (x@np.log(np.where(z>EPS,z,np.nan)))/(x@x)
    return calc(rs_values),calc(dfa_values)


@lru_cache(maxsize=1)
def scaling_null():
    """Finite-window controls. The null is IID Gaussian increments, not actual market evidence."""
    rng=np.random.default_rng(4021)
    x=rng.standard_normal((2048,126))
    stats=(_variogram_windows(x.cumsum(axis=1)),*_scale_windows(x))
    return {key:dict(seed=4021,n=len(y),center=round(float(y.mean()),8),
                     sd=round(float(y.std(ddof=1)),8),q05=round(float(np.quantile(y,.05)),8),
                     q95=round(float(np.quantile(y,.95)),8))
            for key,y in zip(("hurst","hurst_rs","dfa"),stats)}


def entropy(p):
    p=np.clip(p,0.,1.)
    return -(p*np.log2(np.maximum(EPS,p))+(1-p)*np.log2(np.maximum(EPS,1-p)))


def information(r):
    up=(r>0).astype(float).where(r.notna())
    p=up.rolling(20).mean()
    h=entropy(p)
    js=entropy((p+p.shift(20))/2)-(h+h.shift(20))/2
    joint=[]
    for a in (0,1):
        for b in (0,1):
            x=(up.eq(a)&up.shift().eq(b)).astype(float).where(up.notna()&up.shift().notna())
            joint.append(x.rolling(40).mean())
    left=joint[0]+joint[1]
    right=joint[0]+joint[2]
    mi=entropy(left)+entropy(right)+sum(q*np.log2(q.clip(lower=EPS)) for q in joint)
    return h,js.clip(lower=0),mi.clip(lower=0)


def states(r,z):
    """Fixed Gaussian HMM, CUSUM and event intensity. No full-sample smoothing."""
    n=len(z)
    high=HMM_INITIAL
    low_sd,high_sd=HMM_SD
    target_share,alpha,beta=GARCH_BASE
    plus=minus=jump=0.
    hmm,cusum,hawkes,garch=np.full((4,n),np.nan)
    target=pd.Series(np.square(r)).rolling(60,min_periods=20).mean().to_numpy()
    g=np.nan
    for i,u in enumerate(z):
        if np.isfinite(target[i]) and np.isfinite(r[i]):
            if not np.isfinite(g):
                g=target[i]
            g=target_share*target[i]+alpha*r[i]**2+beta*g
            garch[i]=np.sqrt(max(g,0.))
        else:
            g=np.nan
        if not np.isfinite(u):
            high=HMM_INITIAL
            plus=minus=jump=0.
            continue
        u=max(-12.,min(12.,u))
        prior=high_prior(high)
        lo=np.exp(-.5*(u/low_sd)**2)/low_sd
        hi=np.exp(-.5*(u/high_sd)**2)/high_sd
        high=hi*prior/(hi*prior+lo*(1-prior))
        hmm[i]=high
        plus=max(0.,plus+u-.5)
        minus=max(0.,minus-u-.5)
        cusum[i]=float(plus>=3)-float(minus>=3)
        if cusum[i]:
            plus=minus=0.
        jump=.65*jump+.25*float(u<=-1.5)
        hawkes[i]=.05+jump
    return hmm,cusum,hawkes,garch


def _adf(sample,lag):
    """OLS with constant, optional lagged differences. Returns statistic, not p-value."""
    d=np.diff(sample)
    cols=[np.ones(len(d)-lag),sample[lag:-1]]
    if lag:
        cols.append(d[:-1])
    x=np.column_stack(cols)
    if np.ptp(x[:,1])<EPS:
        return np.nan
    coef,_,rank,_=np.linalg.lstsq(x,d[lag:],rcond=1e-10)
    if rank!=x.shape[1]:
        return np.nan
    e=d[lag:]-x@coef
    se2=(e@e)/(len(e)-rank)*np.linalg.pinv(x.T@x,hermitian=True)[1,1]
    return coef[1]/np.sqrt(se2) if se2>1e-20 else np.nan


def _kpss(x):
    x=x-x.mean()
    n=len(x)
    lrv=x@x/n+2*sum((1-i/5)*(x[i:]@x[:-i])/n for i in range(1,5))
    return (x.cumsum()**2).sum()/(n*n*lrv) if lrv>EPS else np.nan


def stationarity(price,other):
    """Estimate all statistics afresh on trailing samples. No past residuals revised."""
    n=len(price)
    adf,kpss,coint,ou,half=np.full((5,n),np.nan)
    for i in range(63,n):
        x=price[i-63:i+1]
        if not np.isfinite(x).all():
            continue
        adf[i],kpss[i]=_adf(x,1),_kpss(x)
        m=other[i-63:i+1]
        if not np.isfinite(m).all():
            continue
        m=m-m.mean()
        if m@m<EPS:
            continue
        residual=x-x.mean()-m*((x@m)/(m@m))
        # With an intercept already in the levels regression, the residual ADF has none.
        # Near-perfect collinearity carries no reliable finite residual test.
        if residual@residual>100*np.sqrt(np.finfo(float).eps)*((x-x.mean())@(x-x.mean())):
            lag0=residual[:-1]
            dy=np.diff(residual)
            norm=lag0@lag0
            if norm>EPS:
                gamma=lag0@dy/norm
                error=dy-gamma*lag0
                se2=error@error/((len(dy)-1)*norm)
                if se2>1e-20:
                    coint[i]=gamma/np.sqrt(se2)
        lag=residual[:-1]
        y=residual[1:]
        dx=lag-lag.mean()
        if dx@dx<EPS:
            continue
        b=(dx@y)/(dx@dx)
        if 0<b<1-1e-6:
            intercept=y.mean()-b*lag.mean()
            sd=np.std(y-intercept-b*lag,ddof=1)/np.sqrt(1-b*b)
            if sd>EPS:
                ou[i]=(intercept/(1-b)-residual[-1])/sd
                half[i]=-np.log(2)/np.log(b)
    return adf,kpss,coint,ou,half


def har(rv):
    """RV denotes standard deviation. Forecast variance via HAR, then convert to sigma."""
    v=pd.Series(np.square(rv)*1e4)
    design=np.column_stack((np.ones(len(rv)),v,v.rolling(5).mean(),v.rolling(22).mean()))
    out=np.full(len(v),np.nan)
    v=v.to_numpy()
    for i in range(64,len(v)):
        j=max(21,i-126)
        a=design[j:i]
        y=v[j+1:i+1]
        ok=np.isfinite(a).all(1)&np.isfinite(y)
        if ok.sum()>=40 and np.isfinite(design[i]).all():
            b=np.linalg.lstsq(a[ok],y[ok],rcond=1e-8)[0]
            out[i]=np.sqrt(max(0.,design[i]@b)*1e-4)
    return out


def shrink_cov(x):
    """Ledoit-Wolf isotropic target, MLE normalisation. Matches sklearn on dense samples."""
    x=x-x.mean(axis=0)
    n,k=x.shape
    emp=(x.T@x)/n
    mu=np.trace(emp)/k
    delta=(np.square(emp).sum()-k*mu**2)/k
    beta=(np.square((x*x).sum(axis=1)).mean()-np.square(emp).sum())/(n*k)
    coef=np.clip(beta/delta,0,1) if delta>1e-30 else 0.
    return (1-coef)*emp+coef*mu*np.eye(k),float(coef)


def common(r):
    a=r.to_numpy()
    risks=np.full_like(a,np.nan)
    resid=np.full_like(a,np.nan)
    if a.shape[1]<2:
        return risks,resid
    w=np.ones(a.shape[1])/a.shape[1]
    for i in range(40,len(r)):
        x=a[i-39:i+1]
        if not np.isfinite(x).all():
            continue
        mat,_=shrink_cov(x)
        sigma=np.sqrt(max(0,w@mat@w))
        if sigma>EPS:
            risks[i]=mat@w/sigma
        if not np.isfinite(a[i-40]).all():
            continue
        prev=a[i-40:i]
        m=prev.mean(0)
        _,s,v=np.linalg.svd(prev-m,full_matrices=False)
        if s[0]>EPS and s[0]-s[1]>EPS:
            delta=a[i]-m
            resid[i]=delta-v[0]*(v[0]@delta)
    return risks,resid


def _fit(x,y,kind):
    """Coordinate descent on standardised inputs, shrink to zero for constant columns."""
    x=np.asarray(x,float)
    y=np.asarray(y,float)
    center=x.mean(0)
    scale=x.std(0)
    scale[scale<EPS]=1.
    z=(x-center)/scale
    intercept=float(y.mean())
    y=y-intercept
    l1=.0003 if kind=="elastic" else 0.
    l2=.12
    b=np.zeros(x.shape[1])
    gram=(z.T@z)/len(y)
    cross=(z.T@y)/len(y)
    for _ in range(60):
        prev=b.copy()
        for j in range(len(b)):
            v=cross[j]-gram[j]@b+gram[j,j]*b[j]
            b[j]=np.sign(v)*max(abs(v)-l1,0)/(gram[j,j]+l2)
        if np.max(abs(b-prev))<1e-10:
            break
    return dict(center=center.tolist(),scale=scale.tolist(),coef=b.tolist(),intercept=intercept,
                n=len(y),l1=l1,l2=l2)


def supervised(features,r,*,train_last=None,locked=None):
    """Tomorrow's return as label is consumed only after it is known. Freeze pooled weights."""
    x=np.stack([features[k].to_numpy() for k in ("mom","volume","kalman","rv","gap")],axis=-1)
    a=r.to_numpy()
    outputs={k:np.full_like(a,np.nan) for k in ("elastic","ridge")}
    fitted={}
    history={} if locked is None else locked["history"]
    if locked is not None and (locked.get("asof")!=train_last or any(t>train_last for t in history)):
        raise ValueError("鎖定權重的日期不符。")
    for i in range(len(a)):
        when=str(r.index[i].date())
        if locked is not None:
            # Replay the same dated fit on all symbols, even in the witness warm-up.
            if train_last and when>train_last and not fitted and history:
                fitted=history[max(history)]
            fitted=history.get(when,fitted)
        elif i>=65 and (train_last is None or when<=train_last) and (i%10==5 or when==train_last):
            inputs=x[max(0,i-180):i].reshape(-1,x.shape[-1])
            labels=a[max(0,i-180)+1:i+1].reshape(-1)
            ok=np.isfinite(inputs).all(1)&np.isfinite(labels)
            if ok.sum()>=60:
                fitted={k:_fit(inputs[ok],labels[ok],k) for k in outputs}
                history[when]=fitted
        for k,model in fitted.items():
            outputs[k][i]=(x[i]-np.array(model["center"]))/np.array(model["scale"])@np.array(model["coef"])+model["intercept"]
    return {k:pd.DataFrame(v,index=r.index,columns=r.columns) for k,v in outputs.items()},dict(asof=train_last,history=history)
