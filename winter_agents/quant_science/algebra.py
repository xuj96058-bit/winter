"""Small, typed scientific expression language. Parsing is never followed by compile/exec/eval.

Inputs are daily matrices. Each operator must preserve the prefix of every input, including masks.
Recursive updates use bounded gains or stable state coefficients. Gaps interrupt the recursion.
"""
from __future__ import annotations

import ast
import math
import operator
import re
from functools import lru_cache

import numpy as np
import pandas as pd

from .catalog import fingerprint, VERSION

WINDOWS={"lag","avg","sd","z","ema","delta","peak","trough","madz"}
SCALARS={"abs","sign","sqrtabs","logabs","tanh","rank","clip"}
PAIRS={"max","min","adapt","residual","kernel","state","flow"}
BINARY={ast.Add:operator.add,ast.Sub:operator.sub,ast.Mult:operator.mul,ast.Div:operator.truediv}
MAX_LEN=480
GUIDE=("Only daily completed observations. One expression, + - * /, unary minus, finite constants "
       "with abs <= 20, no powers or code. Unary abs,sign,sqrtabs,logabs=log1p(abs(x)),tanh,rank "
       "(cross-sectional [-1,1]),clip ([-4,4]). Window operator(x, integer 2..126, lag also 1) from "
       "lag,avg,sd,z,ema,delta,peak,trough,madz. Binary min,max,adapt(x,g) (convex recursive "
       "smoothing with gain clip(abs(g),.02,.98)),residual(x,y) subtracts yesterday's rolling "
       "20-day OLS prediction. kernel(x,y) uses a trailing 32-day Gaussian kernel on x to estimate "
       "next y from completed x_i to y_(i+1) pairs. state(x,p) is x + clip(p,-.98,.98)*prior state. "
       "flow(x,y) is binary transfer entropy from x into y, in bits, on 80 transitions ending today. "
       "blend(x,y,ret) combines tanh forecasts by exponential weights on 32 lagged direction losses "
       "using only daily ret known by that close. <=6 inputs and 32 operators. No intraday or future data.")


def parse(source,available):
    if (type(source) is not str or not source.strip() or len(source)>MAX_LEN
            or not re.fullmatch(r"[a-z0-9_., +*/()\-]+",source) or "**" in source or "//" in source):
        raise ValueError("研究公式僅允許已登記變數和數學算子。")
    try:
        expr=ast.parse(source.strip(),mode="eval").body
    except (ValueError,SyntaxError,OverflowError,RecursionError):
        raise ValueError("數學公式語法無效。") from None
    names=set()
    cost=0
    def check(n,depth=0):
        nonlocal cost
        if depth>10 or cost>32:
            raise ValueError("研究公式超出深度或運算上限。")
        if isinstance(n,ast.Name) and n.id in available:
            names.add(n.id)
            return ("input",n.id)
        if isinstance(n,ast.Constant) and type(n.value) in (float,int) and abs(n.value)<=20:
            return ("number",n.value)
        cost+=1
        child=lambda x:check(x,depth+1)
        if isinstance(n,ast.UnaryOp) and type(n.op)==ast.USub:
            return ("neg",child(n.operand))
        if isinstance(n,ast.BinOp) and type(n.op) in BINARY:
            left=child(n.left)
            right=child(n.right)
            return (type(n.op).__name__,left,right)
        if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and not n.keywords:
            op=n.func.id
            a=n.args
            if (op in WINDOWS and len(a)==2 and type(a[1]) is ast.Constant and type(a[1].value) is int
                    and (1 if op=="lag" else 2)<=a[1].value<=126):
                return (op,child(a[0]),a[1].value)
            if op=="blend" and len(a)==3 and isinstance(a[2],ast.Name) and a[2].id=="ret":
                return (op,child(a[0]),child(a[1]),child(a[2]))
            if (op in SCALARS and len(a)==1) or (op in PAIRS and len(a)==2):
                return (op,*(child(x) for x in a))
        raise ValueError("公式使用未公開的輸入、窗口或算子。")
    node=check(expr)
    if not 1<=len(names)<=6 or cost>32:
        raise ValueError("每條公式須使用一至六個輸入，最多 32 個運算。")
    return node,sorted(names),cost


def _shape(n):
    k=n[0]
    if k=="number":
        return [k]
    if k=="input":
        return n
    args=[_shape(x) for x in n[1:] if isinstance(x,tuple)]
    if k in ("Add","Mult","min","max"):
        args=sorted(args,key=str)
    return [k,*args]


def describe(source,available):
    tree,names,cost=parse(source,available)
    normal=ast.unparse(ast.parse(source.strip(),mode="eval"))
    if len(normal)>MAX_LEN or not re.fullmatch(r"[a-z0-9_., +*/()\-]+",normal):
        raise ValueError("標準化公式超出長度限制。")
    if parse(normal,available)[0]!=tree:
        raise ValueError("公式無法穩定重現。")
    return dict(formula=normal,inputs=names,operators=cost,version=VERSION,clock="1d+1",
                shape=fingerprint(_shape(tree)),identity=fingerprint([VERSION,"1d+1",tree]))


def _adapt(x,y):
    a=x.to_numpy()
    g=y.abs().clip(.02,.98).to_numpy()
    out=np.full_like(a,np.nan,dtype=float)
    state=np.full(a.shape[1],np.nan)
    for i in range(len(a)):
        ok=np.isfinite(a[i])&np.isfinite(g[i])
        state=np.where(ok,np.where(np.isfinite(state),state+g[i]*(a[i]-state),a[i]),np.nan)
        out[i]=state
    return pd.DataFrame(out,index=x.index,columns=x.columns)


def _state(x,p):
    a=x.to_numpy()
    b=p.clip(-.98,.98).to_numpy()
    res=np.full_like(a,np.nan,dtype=float)
    previous=np.zeros(x.shape[1])
    for i in range(len(a)):
        value=a[i]+b[i]*previous
        valid=np.isfinite(value)&(np.abs(value)<1e12)
        previous=np.where(valid,value,0.)
        res[i]=np.where(valid,value,np.nan)
    return pd.DataFrame(res,index=x.index,columns=x.columns)


def _kernel(x,y):
    """Local-constant forecast. The last training match is (x[t-1], y[t]), never y[t+1]."""
    a=x.to_numpy()
    b=y.to_numpy()
    result=np.full_like(a,np.nan,dtype=float)
    if len(a)>=33:
        history=np.lib.stride_tricks.sliding_window_view(a,33,axis=0)
        reference=history[:,:,:-1]
        targets=np.lib.stride_tricks.sliding_window_view(b[1:],32,axis=0)
        scale=reference.std(axis=2,ddof=1,keepdims=True)*.65
        delta=(reference-history[:,:,-1:])/np.where(scale>1e-10,scale,np.nan)
        w=np.exp(-.5*np.square(delta))
        n=w.sum(axis=2)
        support=n*n/np.maximum(np.square(w).sum(axis=2),1e-15)
        result[32:]=(w*targets).sum(axis=2)/np.where((n>1e-10)&(support>=4),n,np.nan)
    return pd.DataFrame(result,index=x.index,columns=x.columns)


def _flow(x,y):
    """I(Y[t] ; X[t-1] | Y[t-1]), trailing 80 complete binary transitions.

    Plug-in association in bits. No causal interpretation or significance claim.
    """
    previous=x.shift(1)
    lagged=y.shift(1)
    valid=previous.notna()&lagged.notna()&y.notna()
    flags=4*(previous>0).astype(int)+2*(lagged>0).astype(int)+(y>0).astype(int)
    probs=[(flags==k).astype(float).where(valid).rolling(80,min_periods=80).mean() for k in range(8)]
    def entropy(ps):
        return -sum(p*np.log2(p.clip(lower=1.e-15)) for p in ps)
    x_past_y=[probs[k]+probs[k+1] for k in (0,2,4,6)]
    y_pair=[probs[k]+probs[k+4] for k in range(4)]
    y_past=[y_pair[0]+y_pair[1],y_pair[2]+y_pair[3]]
    return (entropy(x_past_y)+entropy(y_pair)-entropy(y_past)-entropy(probs)).clip(0,1)


def _blend(x,y,ret):
    """Two expert forecasts. No feedback on trading performance or parameter selection.

    Fixed 32-session finite memory, eta=1/2. The most recent feedback at close t
    compares yesterday's signal to today's close-to-close sign. Trade on t+1 only.
    """
    a=np.tanh(x)
    b=np.tanh(y)
    outcome=np.sign(ret)
    loss_a=((outcome-a.shift(1))/2)**2
    loss_b=((outcome-b.shift(1))/2)**2
    w=1/(1+np.exp(.5*(loss_a-loss_b).rolling(32,min_periods=32).sum()))
    return a*w+(1-w)*b


def _window(op,x,n):
    if op=="lag":
        return x.shift(n)
    if op=="delta":
        return x.diff(n)
    if op=="ema":
        return x.ewm(span=n,adjust=False,min_periods=n).mean().where(x.notna())
    if op in ("z","sd"):
        # Near the asymptote of a decaying intensity, incremental rolling variance can
        # retain round-off from samples that have already left the window. Center each
        # actual window afresh. Keep the input and result bounded for long panels.
        a=np.ascontiguousarray(x.to_numpy(dtype=float))
        out=np.full_like(a,np.nan)
        if len(a)>=n:
            windows=np.lib.stride_tricks.sliding_window_view(a,n,axis=0)
            for start in range(0,len(windows),128):
                view=windows[start:start+128]
                d=view-view.mean(axis=2,keepdims=True)
                scale=np.sqrt(np.einsum("ijk,ijk->ij",d,d)/(n-1))
                target=out[start+n-1:start+n-1+len(view)]
                if op=="sd":
                    target[:]=scale
                else:
                    np.divide(d[:,:,-1],scale,out=target,where=scale>1e-10)
        return pd.DataFrame(out,index=x.index,columns=x.columns)
    r=x.rolling(n)
    if op=="madz":
        def mad(arr):
            m=np.median(arr)
            s=1.4826*np.median(np.abs(arr-m))
            return (arr[-1]-m)/s if s>1e-10 else np.nan
        return r.apply(mad,raw=True)
    return {"avg":r.mean,"peak":r.max,"trough":r.min}[op]()


def compute(source,features):
    tree,names,_=parse(source,features)
    ref=features[names[0]]
    for name in names:
        f=features[name]
        if not (isinstance(f,pd.DataFrame) and f.index.equals(ref.index) and f.columns.equals(ref.columns)
                and f.index.is_monotonic_increasing and f.index.is_unique and f.columns.is_unique
                and len(f)<=2000 and f.shape[1]<=32):
            raise ValueError("各模型的交易時鐘或股票池不一致。")
    def frame(x):
        if not isinstance(x,pd.DataFrame):
            raise ValueError("窗口及非線性算子需要時間序列。")
        return x
    def do(t):
        op=t[0]
        if op=="number": return t[1]
        if op=="input": return features[t[1]]
        a=do(t[1])
        if op=="neg": return -a
        if op in WINDOWS:
            return _window(op,frame(a),t[2])
        if op in SCALARS:
            x=frame(a)
            if op=="rank":
                count=x.count(axis=1)
                return (x.rank(axis=1,method="average")-1).div((count-1).where(count>=2),axis=0)*2-1
            if op=="clip": return x.clip(-4,4)
            if op=="abs": return x.abs()
            if op=="sign": return np.sign(x)
            if op=="logabs": return np.log1p(x.abs())
            if op=="sqrtabs": return np.sqrt(x.abs())
            return np.tanh(x)
        b=do(t[2])
        if op=="flow": return _flow(frame(a),frame(b))
        if op=="blend": return _blend(frame(a),frame(b),frame(do(t[3])))
        if op=="adapt": return _adapt(frame(a),frame(b))
        if op=="state": return _state(frame(a),frame(b))
        if op=="kernel": return _kernel(frame(a),frame(b))
        if op=="residual":
            x,y=frame(a),frame(b)
            v=y.rolling(20).var()
            beta=(x.rolling(20).cov(y)/v.where(v>1e-12)).shift()
            return x-x.rolling(20).mean().shift()-beta*(y-y.rolling(20).mean().shift())
        if op=="Div":
            if isinstance(b,pd.DataFrame):
                b=b.where(b.abs()>1e-10)
            elif abs(b)<1e-10:
                raise ValueError("模型公式存在零分母。")
        if op in ("max","min"):
            result=(np.maximum if op=="max" else np.minimum)(a,b)
        else:
            result={"Add":operator.add,"Sub":operator.sub,"Mult":operator.mul,"Div":operator.truediv}[op](a,b)
        if isinstance(result,pd.DataFrame):
            return result.where(result.abs()<1e12)
        if not math.isfinite(result) or abs(result)>=1e12:
            raise ValueError("模型算術超界。")
        return result
    with np.errstate(over="ignore",divide="ignore",invalid="ignore"):
        out=frame(do(tree))
        return out.where(np.isfinite(out)&(out.abs()<1e12))


@lru_cache(maxsize=256)
def challenge(formula,names):
    """Preflight every invented formula on deterministic artificial inputs, including adversarial tails."""
    rng=np.random.default_rng(117)
    idx=pd.bdate_range("2001-01-01",periods=384)
    def inputs():
        return {key:pd.DataFrame(rng.normal(size=(384,4)),index=idx) for key in sorted(names)}
    data=inputs()
    x=compute(formula,data)
    cut=311
    before=compute(formula,{k:f.iloc[:cut] for k,f in data.items()})
    if not np.allclose(before,x.iloc[:cut],equal_nan=True,atol=1e-8,rtol=1e-7):
        raise ValueError("合成試驗發現提前使用未來觀察。")
    for f in data.values():
        f.iloc[30:45]=np.nan
        f.iloc[170:200]=0.
        f.iloc[cut:]=1e9
    altered=compute(formula,data)
    if np.isinf(altered.to_numpy()).any() or x.notna().sum().sum()<32 or np.nanstd(x.to_numpy())<1e-9:
        raise ValueError("公式在合成試驗無變異、暖機過長或出現異常值。")
    return dict(seed=117,prefix_days=cut,observations=int(x.notna().sum().sum()),passed=True)
