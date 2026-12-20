"""A second, restricted process for a selected estimator.

The fast evaluator and a second implementation on dense artificial data must agree.
Only JSON arrays enter and leave. No source text is executed.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from statistics import median
import sys


def _reference(tree,bank,np):
    """Independent equations for every registered operation on a small synthetic panel."""
    def go(node):
        op=node[0]
        if op=="input":
            return bank[node[1]]
        if op=="number":
            return float(node[1])
        a=go(node[1])
        if op=="neg":
            return -a
        if op in ("Add","Sub","Mult","Div","min","max","adapt","residual","state","kernel","blend","flow"):
            b=go(node[2])
            if op=="Add": return a+b
            if op=="Sub": return a-b
            if op=="Mult": return a*b
            if op=="min": return np.minimum(a,b)
            if op=="max": return np.maximum(a,b)
            if op=="Div": return np.divide(a,np.where(np.abs(b)>1e-10,b,np.nan))
        if op=="abs": return np.abs(a)
        if op=="sign": return np.sign(a)
        if op=="tanh": return np.tanh(a)
        if op=="sqrtabs": return np.sqrt(np.abs(a))
        if op=="logabs": return np.log1p(np.abs(a))
        if op=="clip": return np.clip(a,-4,4)
        res=np.full_like(a,np.nan)
        if op=="rank":
            for i,x in enumerate(a):
                valid=x[np.isfinite(x)]
                if len(valid)>1:
                    for j,z in enumerate(x):
                        if np.isfinite(z):
                            res[i,j]=((valid<z).sum()-(valid>z).sum())/(len(valid)-1)
            return res
        if op=="adapt":
            for i,(x,g) in enumerate(zip(a,b)):
                gain=np.minimum(.98,np.maximum(.02,abs(g)))
                p=res[i-1]
                v=np.where(np.isfinite(p),gain*x+(1-gain)*p,x)
                res[i]=np.where(np.isfinite(gain)&np.isfinite(x),v,np.nan)
            return res
        if op=="state":
            for i in range(len(a)):
                for j,x in enumerate(a[i]):
                    if math.isfinite(x) and math.isfinite(b[i,j]):
                        prev=res[i-1,j]
                        value=x+max(-.98,min(.98,b[i,j]))*(prev if math.isfinite(prev) else 0.)
                        if abs(value)<1e12:
                            res[i,j]=value
            return res
        if op=="flow":
            for j in range(a.shape[1]):
                for i in range(80,len(a)):
                    x=a[i-80:i,j]
                    y=b[i-80:i+1,j]
                    if not np.isfinite(x).all() or not np.isfinite(y).all():
                        continue
                    ix=4*(x>0)+2*(y[:-1]>0)+(y[1:]>0)
                    cube=np.bincount(ix,minlength=8).reshape(2,2,2)
                    score=0.
                    for u,v,w in zip(*cube.nonzero()):
                        joint=int(cube[u,v,w])
                        numerator=joint*int(cube[:,v,:].sum())
                        denominator=int(cube[u,v,:].sum())*int(cube[:,v,w].sum())
                        score+=joint*math.log2(numerator/denominator)/80
                    res[i,j]=max(0.,min(1.,score))
            return res
        if op=="blend":
            c=np.sign(go(node[3]))
            for i in range(32,len(a)):
                answer=c[i-31:i+1]
                scores=[]
                for signal in (a,b):
                    errors=np.tanh(signal[i-32:i])-answer
                    scores.append(np.exp(-np.sum(errors*errors,axis=0)/8))
                res[i]=(scores[0]*np.tanh(a[i])+scores[1]*np.tanh(b[i]))/(scores[0]+scores[1])
            return res
        if op=="kernel":
            for i in range(32,len(a)):
                for j,x in enumerate(a[i]):
                    prior=a[i-32:i,j]
                    scale=prior.std(ddof=1)*.65
                    if not math.isfinite(x) or not scale>1e-10:
                        continue
                    w=np.array([math.exp(-.5*((x-z)/scale)**2) for z in prior])
                    if w.sum()>1e-10 and w.sum()**2/max(w@w,1e-15)>=4:
                        res[i,j]=w@b[i-31:i+1,j]/w.sum()
            return res
        if op=="residual":
            for i in range(20,len(a)):
                x=b[i-20:i]
                y=a[i-20:i]
                xc=x-x.mean(0)
                m=xc.var(0,ddof=1)
                beta=(xc*(y-y.mean(0))).sum(0)/(19*np.where(m>1e-12,m,np.nan))
                res[i]=a[i]-y.mean(0)-beta*(b[i]-x.mean(0))
            return res
        n=node[2]
        if op in ("lag","delta"):
            res[n:]=a[:-n] if op=="lag" else a[n:]-a[:-n]
            return res
        if op=="ema":
            alpha=2/(n+1)
            for j,col in enumerate(a.T):
                count=0
                state=None
                old=1
                for i,x in enumerate(col):
                    if state is not None:
                        old*=1-alpha
                    if not math.isfinite(x):
                        continue
                    state=x if state is None else (old*state+alpha*x)/(old+alpha)
                    old=1
                    count+=1
                    if count>=n:
                        res[i,j]=state
            return res
        for i in range(n-1,len(a)):
            t=a[i-n+1:i+1]
            if op=="avg": res[i]=t.mean(0)
            elif op=="sd": res[i]=t.std(0,ddof=1)
            elif op=="peak": res[i]=t.max(0)
            elif op=="trough": res[i]=t.min(0)
            elif op=="z":
                s=t.std(0,ddof=1)
                res[i]=(t[-1]-t.mean(0))/np.where(s>1e-10,s,np.nan)
            elif op=="madz":
                for j,col in enumerate(t.T):
                    if np.isfinite(col).all():
                        center=median(col)
                        m=1.4826*median(abs(col-center))
                        if m>1e-10:
                            res[i,j]=(col[-1]-center)/m
            else:
                raise ValueError()
        return res
    return go(tree)


def calc(payload):
    import numpy as np
    import pandas as pd
    from quant_science import algebra
    supplied=payload["inputs"]
    expr=payload["formula"]
    tree,names,_=algebra.parse(expr,supplied)
    if set(names)!=set(supplied):
        raise ValueError()
    rng=np.random.default_rng(317)
    test={s:rng.normal(size=(320,4)) for s in names}
    for x in test.values():
        x[79:82,1]=np.nan
    with np.errstate(all="ignore"):
        expected=_reference(tree,test,np)
        actual=algebra.compute(expr,{k:pd.DataFrame(v) for k,v in test.items()}).to_numpy()
    if not np.allclose(expected,actual,atol=3e-7,rtol=1e-5,equal_nan=True):
        raise ArithmeticError()
    tables={k:pd.DataFrame(t,dtype=float) for k,t in supplied.items()}
    result=algebra.compute(expr,tables)
    with np.errstate(all="ignore"):
        replay=_reference(tree,{k:t.to_numpy() for k,t in tables.items()},np)
    if not np.allclose(replay,result.to_numpy(),atol=3e-7,rtol=1e-5,equal_nan=True):
        raise ArithmeticError()
    return dict(score=result.astype(object).where(np.isfinite(result),None).values.tolist(),
                oracle=dict(seed=317,days=320,symbols=4,replayed_cells=int(result.size),passed=True))


def main():
    sys.path.append(str(Path(__file__).resolve().parent.parent))
    from quant_science.paper_worker import limit
    limit(1536)
    import pandas,numpy
    from quant_science import algebra
    def deny(event,args):
        if event.startswith(("socket.","subprocess.","os.system","os.spawn","ctypes.")):
            raise PermissionError()
        if event=="open" and (len(args)<3 or not isinstance(args[2],int) or args[2]&3):
            raise PermissionError()
    sys.addaudithook(deny)
    raw=sys.stdin.buffer.read(10*1024**2)
    data=json.loads(raw)
    out=calc(data)
    sys.stdout.buffer.write(json.dumps(out,allow_nan=False).encode())


if __name__=="__main__":
    try:
        main()
    except ArithmeticError:
        sys.exit(3)
    except Exception:
        sys.exit(2)
