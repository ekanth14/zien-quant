"""Local model checks. The debate must approve, and classifiers can only veto."""
import json
import math
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen
from . import sidecar

DEBATE = threading.Lock()


def local_json(port, route, body=None, token=None, timeout=3):
    headers = {"Content-Type":"application/json"}
    if token:
        headers["Authorization"] = "Bearer "+token
    req = Request(f"http://127.0.0.1:{port}{route}",data=json.dumps(body).encode() if body is not None else None,headers=headers)
    with urlopen(req,timeout=timeout) as response:
        return json.loads(response.read(2_000_000))


def chat_models():
    names = []
    for item in local_json(11434,"/api/tags").get("models",[]):
        name = item["name"]
        info = local_json(11434,"/api/show",{"model":name})
        if "completion" in info.get("capabilities",[]):
            names.append(name)
    return names


def debate(intent, model=None):
    if not DEBATE.acquire(blocking=False):
        return {"verdict":"REJECT","conviction":0,"reason":"DEBATE_BUSY"}
    try:
        installed = chat_models()
        selected = model or os.getenv("INDIA_DEBATE_MODEL","qwen3:8b")
        if selected not in installed:
            selected = next(iter(installed),None)
        if not selected:
            raise ValueError("No chat model")
        result = local_json(11434,"/api/chat",{"model":selected,"stream":False,"think":False,"format":"json",
            "options":{"temperature":0,"num_predict":1500},"messages":[
                {"role":"system","content":"Review one proposed NSE cash equity paper trade. With side SHORT it sells first and buys back the same day, so it gains when the price falls; otherwise it buys first. Give independent bull and bear theses on the share price and a risk summary, each under 40 words. Reject missing evidence. Return JSON with string bull, bear, risk, verdict APPROVE or REJECT and integer conviction 0 through 10. Never propose a different trade, quantity or price."},
                {"role":"user","content":json.dumps(intent)}]},timeout=180)
        answer = json.loads(result["message"]["content"])
        conviction = answer["conviction"]
        if type(conviction) is not int or not 0<=conviction<=10 or answer["verdict"] not in ("APPROVE","REJECT"):
            raise ValueError("Invalid verdict")
        if any(not isinstance(answer.get(k),str) or not answer[k].strip() for k in ("bull","bear","risk")):
            raise ValueError("Incomplete debate")
        return {**{k:answer[k] for k in ("bull","bear","risk","conviction")},"model":selected,
                "verdict":answer["verdict"] if conviction>=6 else "REJECT"}
    except Exception:
        return {"verdict":"REJECT","conviction":0,"reason":"DEBATE_UNAVAILABLE_OR_INVALID"}
    finally:
        DEBATE.release()


def meta(intent, timeout=60):
    out = {"thx02_p":None,"laya_p":None,"mean_p":None,"quality":None,"errors":[]}
    try:
        port,token = sidecar.connection()
        res = local_json(port,"/decide",{"state":json.dumps(intent),"questions":{
            "take":{"type":"noul","instructions":"Will this Indian equity reach its target before stop within the stated horizon?",
                    "criteria":{"true":"Target first","false":"Stop first or time expires"}},
            "quality":{"type":"score","instructions":"Rate this proposed setup in its stated direction","criteria":["very poor","poor","average","good","excellent"]}}},
            token=token,timeout=timeout)
        ps,qs = [],[]
        for name in ("thx02","laya"):
            ans = res.get("models",{}).get(name,{}).get("answers",{})
            p = ans.get("take",{}).get("noul")
            q = ans.get("quality",{}).get("score")
            if type(p) in (float,int) and math.isfinite(p) and 0<=p<=1:
                out[name+"_p"] = p
                ps.append(p)
            else:
                out["errors"].append(name)
            if type(q) in (float,int) and 0<=q<=4:
                qs.append(q)
        out.update(mean_p=sum(ps)/len(ps) if ps else None,quality=sum(qs)/len(qs) if qs else None)
    except Exception:
        out["errors"].append("sidecar_unavailable")
    return out


def enforced():
    """Whether the second opinion may refuse a trade."""
    return os.getenv("META_ENFORCE")=="1"


def assess(intent):
    """The debate, and the second opinion when it may refuse the trade. Otherwise nothing waits for it: see Fleet.second_opinion."""
    if not enforced():
        return {**debate(intent),"meta":{"mean_p":None},"meta_veto":False}
    with ThreadPoolExecutor(max_workers=2) as thread:
        future = thread.submit(meta,intent)
        answer = debate(intent)
        opinion = future.result()
    return {**answer,"meta":opinion,"meta_veto":opinion["mean_p"] is not None and opinion["mean_p"]<.5}
