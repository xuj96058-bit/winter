"""Bounded numerical reference worker in Winter's separate SciPy/statsmodels environment.

Only numeric panels, a fixed operation name and dimensions. No Winter imports, model code,
credentials, tickers, process environment inheritance, live accounts or network inputs.
Adaptations of 51bodila/quant-trading-math 19e5237, see docs/qtmath-LICENSE.txt.
"""
from __future__ import annotations

import json
import math
import sys

import numpy as np
from scipy import optimize, signal, special, stats


def _panel(data):
    a=np.asarray(data,dtype=float)
    if a.ndim!=2 or not 1<=len(a)<=2000 or not 1<=a.shape[1]<=32 or np.isinf(a).any():
        raise ValueError("panel")
    return a


def _array(a):
    return np.where(np.isfinite(a),a.astype(object),None).tolist()


def _emissions(x,mu,sd):
    a=x[...,None]
    return np.where(np.isfinite(a),np.maximum(1e-120,
                    np.exp(-.5*((a-mu)/sd)**2)/(sd*np.sqrt(2*np.pi))),1.)


def _fit_hmm(x,k,record):
    """Scaled Baum-Welch on parallel series. Gaps split both passes and transition counts."""
    good=np.isfinite(x)
    n=int(good.sum())
    if n<70*k or np.nanstd(x)<.06:
        return None
    mu=np.zeros(k)
    sd=np.linspace(.58,1.78,k)
    trans=np.full((k,k),.08/(k-1))
    np.fill_diagonal(trans,.92)
    a=np.empty((*x.shape,k))
    prior=np.ones(k)/k
    layers=good[1:]&good[:-1]
    begin=good&~np.vstack([np.zeros_like(good[:1]),good[:-1]])
    if layers.sum()<.7*n:
        return None
    old=None
    for iteration in range(60):
        record["evaluations"]=iteration+1
        emit=_emissions(x,mu,sd)
        ll=0.
        for i in range(len(x)):
            q=emit[i]*(prior if not i else np.where(good[i-1,:,None],a[i-1]@trans,prior))
            mass=q.sum(1,keepdims=True)
            ll+=float(np.log(mass).sum())
            a[i]=q/mass
        if old is not None and abs(ll-old)<.00008*n:
            break
        old=ll
        b=np.ones_like(a)
        for i in range(len(a)-2,-1,-1):
            q=(emit[i+1]*b[i+1])@trans.T
            b[i]=np.where(layers[i,:,None],q/q.sum(1,keepdims=True),1.)
        posterior=a*b
        posterior/=posterior.sum(2,keepdims=True)
        joint=a[:-1,:,:,None]*trans*(emit[1:]*b[1:])[:,:,None,:]
        joint/=joint.sum(axis=(2,3),keepdims=True)
        counts=joint[layers].sum(axis=0)+.01
        trans=counts/counts.sum(1,keepdims=True)
        pi=posterior[begin].sum(0)+.1
        prior=pi/pi.sum()
        state=posterior[good]
        size=state.sum(0)
        if size.min()<max(6,.025*n):
            return None
        u=x[good][:,None]
        mu=(state*u).sum(0)/size
        sd=np.sqrt((state*(u-mu)**2).sum(0)/size)
        if not (np.all(sd>=.10) and np.all(sd<=8)):
            return None
    else:
        return None
    order=np.argsort(sd)
    if sd[order[-1]]<1.05*sd[order[-2]]:
        return None
    return dict(k=k,mu=mu[order].tolist(),sd=sd[order].tolist(),p=trans[np.ix_(order,order)].tolist(),
                prior=prior[order].tolist(),iterations=iteration+1,n=n)


def _hpath(z,model):
    """Log-domain filtering, posterior high-volatility probability and predictive log scores."""
    p,sd,mu,initial=(np.array(model[k]) for k in ("p","sd","mu","prior"))
    f=np.full_like(z,np.nan)
    loss=np.full_like(z,np.nan)
    likelihood=np.log(_emissions(z,mu,sd))
    prior=np.tile(initial,(z.shape[1],1))
    for i in range(len(z)):
        den=np.log(prior)+likelihood[i]
        normalizer=np.logaddexp.reduce(den,axis=1)
        post=np.exp(den-normalizer[:,None])
        ok=np.isfinite(z[i])
        f[i,ok]=post[ok,-1]
        loss[i,ok]=-normalizer[ok]
        prior=np.where(ok[:,None],post@p,initial)
    return f,loss


def _runs(x):
    for j,a in enumerate(x.T):
        mask=np.r_[False,np.isfinite(a),False]
        cuts=np.flatnonzero(mask[1:]!=mask[:-1]).reshape(-1,2)
        for lo,hi in cuts:
            yield j,slice(lo,hi),a[lo:hi]


def _gpath(u,theta):
    """Unconditional variance at each contiguous start. Also returns the next-day forecast."""
    omega,alpha,beta=theta
    initial=omega/(1-alpha-beta)
    following=signal.lfilter([1],[1,-beta],omega+alpha*u*u,zi=[beta*initial])[0]
    variance=np.r_[initial,following[:-1]]
    return following,.5*(np.log(2*np.pi*variance)+u*u/variance)


def _fit_garch(x,a0,b0):
    # Percent log returns. A bounded change of variables enforces positive unconditional
    # variance and alpha+beta<1 on every optimizer evaluation, including early failures.
    scale=float(np.nanmean(x*x))
    n=int(np.isfinite(x).sum())
    segments=[v for _,_,v in _runs(x)]
    if n<125 or sum(len(v) for v in segments if len(v)>1)<.75*n or scale<1e-9 or np.nanstd(x)<1e-6:
        return None,0
    def parameters(v):
        logvar,persistence,share=v
        return [float(scale*np.exp(logvar)*(1-persistence)),float(share*persistence),
                float((1-share)*persistence)]
    def objective(v):
        par=parameters(v)
        return sum(float(_gpath(y,par)[1].sum()) for y in segments)/n
    res=optimize.minimize(objective,[0.,a0+b0,a0/(a0+b0)],method="L-BFGS-B",
        bounds=[(-4.,4.),(.02,.997),(.005,.995)],options=dict(maxiter=70,maxfun=400,ftol=1e-10))
    if not res.success or not np.isfinite(res.fun):
        return None,int(res.nfev)
    return dict(theta=parameters(res.x),iterations=int(res.nit),n=n),int(res.nfev)


def _gpanel(x,model):
    f=np.full_like(x,np.nan)
    loss=np.full_like(x,np.nan)
    for j,span,a in _runs(x):
        v,l=_gpath(a,model["theta"])
        f[span,j]=np.sqrt(v)/100.
        loss[span,j]=l
    return f,loss


def _window(r,z):
    """Independent trailing tuning split. No holdout input. Keep even a failed fit in the ledger."""
    trials=[]
    winner={}
    selection={}
    for kind,x,configs,path in (("hmm",z,[(2,),(3,),(4,)],_hpath),
                                 ("garch",r,[(.08,.90),(.18,.68)],_gpanel)):
        # An IID Gaussian is an explicit alternative to claiming any latent regimes
        # or variance dynamics. It cannot become a trading input.
        train=x[:-21]
        u=train[np.isfinite(train)]
        d=2 if kind=="hmm" else 1
        null=dict(model=kind+"_null",n=len(u),parameters=d,config=[],accepted=False,evaluations=0)
        if len(u)>=125:
            scale=float(np.var(u) if kind=="hmm" else np.mean(u*u))
            if scale>1e-12:
                null.update(bic=len(u)*(math.log(2*math.pi*scale)+1)+d*math.log(len(u)),evaluations=1)
        if "bic" not in null:
            null["reason"]="insufficient_or_constant"
        trials.append(null)
        selection[kind]=dict(supported=False,states=None,reason="no_stable_fit")
        scores=[]
        for cfg in configs:
            record=dict(model=kind,config=list(cfg),accepted=False,evaluations=0)
            trials.append(record)
            if np.isfinite(x[:-21]).sum()<125:
                record["reason"]="sample"
                continue
            if kind=="hmm":
                m=_fit_hmm(x[:-21],cfg[0],record)
            else:
                m,record["evaluations"]=_fit_garch(x[:-21],*cfg)
            if m is None:
                record["reason"]="insufficient_or_unstable_fit"
                continue
            _,cost=path(x,m)
            tail=cost[-21:]
            # k(k-1) transitions, k-1 initial masses and k means plus k variances.
            k=m.get("k",0)
            record["parameters"]=k*k+2*k-1 if k else 3
            record["bic"]=2*float(np.nansum(cost[:-21]))+record["parameters"]*math.log(m["n"])
            record["n"]=int(np.isfinite(tail).sum())
            if record["n"]<24 or np.isfinite(tail).any(1).sum()<15:
                record["reason"]="tuning_sample"
                continue
            # Normalize by date, not by symbol count. All alternatives share one mask.
            dates=np.isfinite(tail).any(1)
            values=np.nanmean(tail[dates],axis=1)
            record["loss"]=float(values.mean())
            scores.append((record,m,values))
        if scores:
            if kind=="hmm":
                # The estimation window must first support the added complexity.
                ceiling=min(scores,key=lambda t:t[0]["bic"])[1]["k"]
                for test in scores:
                    test[0]["supported"]=test[1]["k"]<=ceiling
                scores=[v for v in scores if v[0]["supported"]]
            best=min(scores,key=lambda s:s[0]["loss"])
            chosen=best
            if kind=="hmm":
                # Prefer fewer states if the paired loss difference is within one
                # block-based SE. A complexity heuristic, not a significance test.
                for test in scores:
                    delta=test[2]-best[2]
                    blocks=[float(v.mean()) for v in np.array_split(delta,3)]
                    se=float(np.std(blocks,ddof=1)/math.sqrt(len(blocks)))
                    gap=float(delta.mean())
                    test[0].update(gap=gap,paired_se=se)
                    if gap<=se and test[1]["k"]<chosen[1]["k"]:
                        chosen=test
                p=np.asarray(chosen[1]["p"])
                chosen[1]["duration"]=(1./(1.-np.diag(p))).tolist()
            # Keep the best stable challenger for diagnostic replay even when the simple
            # model wins. Only the latter decision controls eligibility for research.
            supported=bool("bic" in null and chosen[0]["bic"]<null["bic"])
            selection[kind]=dict(supported=supported,
                   states=(chosen[1]["k"] if supported else 1) if kind=="hmm" else None,
                   reason="fit" if supported else "iid_preferred")
            chosen[0]["accepted"]=True
            winner[kind]=chosen[1]
    return dict(winner=winner,trials=trials,selection=selection)


def learn(req):
    z=_panel(req["z"])
    r=_panel(req["r"])*100.
    if r.shape!=z.shape:
        raise ValueError("alignment")
    # The host supplies a registered cadence, never per-candidate optimized endpoints.
    indices=req["indices"]
    if len(indices)>24 or indices!=sorted(set(indices)) or any(i<125 or i>=len(r) for i in indices):
        raise ValueError("cadence")
    history=[]
    h=np.full_like(z,np.nan)
    g=np.full_like(z,np.nan)
    for i,end in zip(indices,indices[1:]+[len(z)]):
        span=slice(max(0,i-209),i+1)
        entry=_window(r[span],z[span])
        history.append(entry)
        m=entry["winner"]
        if "hmm" in m:
            h[i:end]=_hpath(z[i:end],m["hmm"])[0]
        if "garch" in m:
            g[i:end]=_gpanel(r[i:end],m["garch"])[0]
    return dict(history=history,hmm=_array(h),garch=_array(g))


def _evidence(values,benchmark,totals=None):
    """Independent statsmodels HAC and SciPy moments. Raw, not excess, kurtosis."""
    from statsmodels.regression.linear_model import OLS
    from statsmodels.stats.sandwich_covariance import cov_hac
    r=np.asarray(values,float)
    n=len(r)
    if r.ndim!=1 or not 1<=n<=2000 or not np.isfinite(r).all() or r.min()<=-1:
        raise ValueError("returns")
    c=np.r_[1.,np.cumprod(1+r)]
    peak=np.maximum.accumulate(c)
    high=np.flatnonzero(peak==c)
    duration=int(np.max(np.diff(np.r_[high,len(c)])-1))
    q=float(np.percentile(r,5))
    out=dict(total=float(c[-1]-1),underwater=duration,mdd=float(np.max(1-c/peak)),var=-q,
             es=-float(r[r<=q].mean()))
    if totals is not None:
        count,wins,losses,gain,loss=totals
        if not (0<=wins+losses<=count and min(wins,losses,gain,loss)>=0):
            raise ValueError("kelly")
        fraction=None
        if count>=30 and wins and losses:
            # Per unit stake, p - (1-p) * average loss / average win. Zeros count as non-wins.
            fraction=(wins-(count-wins)*loss*wins/(losses*gain))/(4*count)
        out["kelly"]=fraction
    if n<12 or np.std(r,ddof=1)<=1e-12:
        return out
    hac=OLS(r,np.ones((n,1))).fit()
    variance=float(cov_hac(hac,nlags=5,use_correction=True)[0,0])
    s=float(np.mean(r)/np.std(r,ddof=1))
    third=float(stats.skew(r))
    fourth=float(stats.kurtosis(r,fisher=False))
    v=1-third*s+.25*(fourth-1)*s**2
    out.update(sr=s,t=s*np.sqrt(n),lo_t=float(r.mean()/np.sqrt(variance)) if variance>1e-24 else None)
    if v>0:
        out["psr"]=float(special.ndtr(s*np.sqrt((n-1)/v)))
        if benchmark is not None:
            out["adjusted"]=float(special.ndtr((s-benchmark)*np.sqrt((n-1)/v)))
            out["minimum"]=(1+v*(special.ndtri(.95)/(s-benchmark))**2 if s>benchmark else None)
    return out


def verify(req):
    """Two-step Engle-Granger, portfolio optimum and independent evidence on realized paths."""
    from statsmodels.tsa.adfvalues import mackinnoncrit
    from statsmodels.tsa.stattools import adfuller,coint
    from statsmodels.stats.diagnostic import acorr_ljungbox
    if len(req["pairs"])>128 or len(req["returns"])>32 or len(req["portfolios"])>96:
        raise ValueError("capacity")
    residual=[]
    integrated=[]
    for pair in req["pairs"]:
        a=_panel(pair)
        if a.shape!=(64,2) or not np.isfinite(a).all():
            raise ValueError("cointegration")
        t=coint(a[:,0],a[:,1],trend="c",maxlag=0,autolag=None)[0]
        residual.append(float(t))
        def possible_i1(v):
            try:
                level=adfuller(v,regression="c",maxlag=1,autolag=None)
                diff=adfuller(np.diff(v),regression="c",maxlag=1,autolag=None)
                return bool(level[0]>=level[4]["5%"] and diff[0]<diff[4]["5%"])
            except (ValueError,np.linalg.LinAlgError):
                return False
        integrated.append(all(possible_i1(v) for v in a.T))
    diagnostics=[]
    if len(req.get("residuals",[]))>32:
        raise ValueError("residuals")
    for residuals in req.get("residuals",[]):
        u=np.asarray(residuals,float)
        if u.ndim!=1 or not 40<=len(u)<=2000 or not np.isfinite(u).all():
            raise ValueError("residuals")
        def probability(v):
            if np.ptp(v)<1e-12:
                return None
            p=float(acorr_ljungbox(v,lags=[5],return_df=True)["lb_pvalue"].iloc[0])
            return p if math.isfinite(p) else None
        diagnostics.append(dict(n=len(u),p=probability(u),squared_p=probability(u*u)))
    risk=[]
    for row in req["portfolios"]:
        # Direct Ledoit-Wolf outer-product dispersion, independent of the host shortcut.
        x=_panel(row["returns"])
        rows,n=x.shape
        if not 42<=rows<=63 or n<3 or not np.isfinite(x).all():
            raise ValueError("covariance")
        d=x-np.mean(x,axis=0)
        sample=np.cov(x,bias=True,rowvar=False)
        target=np.eye(n)*(np.trace(sample)/n)
        delta=float(np.linalg.norm(sample-target,"fro")**2)
        beta=float(np.square(d[:,:,None]*d[:,None,:]-sample).sum())/rows**2
        weight=min(1.,beta/delta) if delta>1e-30*n else 0.
        cov=sample+weight*(target-sample)
        scale=float(np.trace(cov)/n)
        a=cov/scale
        res=optimize.minimize(lambda x:float(x@a@x),np.full(n,1/n),jac=lambda x:2*a@x,
            method="SLSQP",bounds=[(0,.4)]*n,constraints={"type":"eq","fun":lambda x:x.sum()-1},
            options={"ftol":1e-12,"maxiter":200})
        risk.append(dict(variance=float(res.fun*scale) if res.success else None,
                         matrix=cov.tolist(),shrink=weight))
    return dict(critical=mackinnoncrit(N=2,regression="c",nobs=63).tolist(),statistics=residual,
                integrated=integrated,residuals=diagnostics,
                metrics=[_evidence(v["path"],v["benchmark"],v.get("totals")) for v in req["returns"]],risk=risk)


def main():
    from pathlib import Path
    from importlib.metadata import version
    sys.path.append(str(Path(__file__).resolve().parent.parent))
    from quant_science.paper_worker import limit
    limit(1536,seconds=60)
    def deny(event,args):
        if event.startswith(("socket.connect","socket.getaddrinfo","subprocess.","os.system","os.spawn")):
            raise PermissionError()
        if event=="open" and len(args)>2 and isinstance(args[2],int) and args[2]&3:
            raise PermissionError()
    sys.addaudithook(deny)
    raw=sys.stdin.buffer.read(8_000_001)
    if len(raw)>8_000_000:
        raise ValueError("payload")
    data=json.loads(raw)
    result={"learn":learn,"verify":verify}[data["op"]](data)
    result["environment"]={p:version(p) for p in ("scipy","numpy","statsmodels","pandas")}
    sys.stdout.write(json.dumps(result,allow_nan=False,separators=(",",":")))


if __name__=="__main__":
    main()
