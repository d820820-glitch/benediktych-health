"""Personal wishes and reproducible observations from the owner's active diary."""
from collections import defaultdict
from datetime import date, time, timedelta
from statistics import median
import unicodedata


def label(value):
    if not isinstance(value,str):
        return ""
    return " ".join(unicodedata.normalize("NFKC",value).casefold().replace("ё","е").split())


def validate_preference(data):
    scope, _, subject = label(data.get("topic")).partition(":")
    if scope.strip() not in {"еда","время","ответ","распорядок","привычки"} or not subject.strip() or ":" in subject:
        raise ValueError("Укажите тему пожелания, например «еда:кинза» или «время:обед».")
    if scope=="привычки" and subject.strip()!="все":
        raise ValueError("Для управления наблюдениями используйте «привычки:все».")
    if data.get("mode") not in ("учитывать","не учитывать","сбросить"):
        raise ValueError("Укажите, учитывать ли это пожелание.")
    if data["mode"]=="учитывать" and not label(data.get("value")):
        raise ValueError("Нужны слова владельца о его предпочтении.")
    if "preferred_time" in data:
        value = data["preferred_time"]
        if scope!="время" or not isinstance(value,str) or len(value)!=5 or time.fromisoformat(value).strftime("%H:%M")!=value:
            raise ValueError("Для удобного времени используйте ЧЧ:ММ.")


def topic_key(value):
    scope,subject=label(value).split(":",1)
    return scope.strip()+":"+subject.strip()


def minute_distance(a,b):
    diff=abs(a-b)
    return min(diff,1440-diff)


def typical_time(times_by_date):
    # Each day has one vote. Ignore a day with multiple conflicting times for the same meal.
    daily = []
    for times in times_by_date.values():
        first=min(times)
        offsets=[(t-first+720)%1440-720 for t in times]
        if max(offsets)-min(offsets)<=60:
            daily.append((first+round(median(offsets)))%1440)
    if len(daily)<3:
        return None
    best=max(([t for t in daily if minute_distance(t,center)<=30] for center in sorted(daily)),
             key=len)
    if len(best)<3 or 3*len(best)<2*len(daily):
        return None
    center=best[0]
    minutes=(center+round(median([(t-center+720)%1440-720 for t in best])))%1440
    return {"time":f"{minutes//60:02d}:{minutes%60:02d}","days":len(best),"observed_days":len(daily)}


def memory(entries, as_of, now=None):
    end=date.fromisoformat(as_of)
    start=(end-timedelta(days=27)).isoformat()
    chosen={}
    times=defaultdict(lambda:defaultdict(set))
    foods=defaultdict(set)
    for entry in entries:
        stamp,data=entry["date"],entry["data"]
        if stamp>as_of:
            continue
        if entry["kind"]=="preference":
            if data.get("until") and data["until"]<as_of:
                continue
            key=topic_key(data["topic"])
            if key not in chosen or stamp>=chosen[key]["date"]:
                chosen[key]=entry
            continue
        if entry["kind"]!="meal" or stamp<start or data["status"]!="съедено" or data.get("routine") is False:
            continue
        at=data.get("time")
        if now and stamp==as_of and at and at>now:
            continue
        slot=label(data.get("slot"))
        if slot and at:
            t=time.fromisoformat(at)
            times[slot][stamp].add(60*t.hour+t.minute)
        for value in data.get("food_tags",[]):
            if label(value):
                foods[label(value)].add(stamp)

    current={k:e for k,e in chosen.items() if e["data"]["mode"]!="сбросить"}
    preferences=[]
    muted=[]
    for key,e in sorted(current.items()):
        data=e["data"]
        if data["mode"]=="не учитывать":
            muted.append(key)
        else:
            item={"topic":key,"value":data["value"],"date":e["date"],"id":e["id"]}
            for field in ("preferred_time","until"):
                if data.get(field):
                    item[field]=data[field]
            preferences.append(item)
    habits=[]
    if "привычки:все" not in muted:
        for slot,days in sorted(times.items()):
            topic="время:"+slot
            if topic not in current:
                pattern=typical_time(days)
                if pattern:
                    habits.append({"topic":topic,**pattern})
        for food,days in sorted(foods.items()):
            topic="еда:"+food
            if len(days)>=3 and topic not in current:
                habits.append({"topic":topic,"days":len(days)})
    return {"preferences":preferences,"observations":habits,"muted_topics":muted,"from":start,"through":as_of}


def personalize_plan(plan, context):
    plan["personal_context"]=context
    if plan.get("target_type")!="maintenance" or "local_window" not in plan:
        return plan
    topic="время:"+label(plan["slot"])
    preferred=next((p["preferred_time"] for p in context["preferences"]
                    if p["topic"]==topic and "preferred_time" in p),None)
    observed=next((h["time"] for h in context["observations"] if h["topic"]==topic),None)
    candidate=preferred or observed
    lo,hi=plan["local_window"]
    if candidate and lo<=candidate<=hi:
        plan.update(suggested_time=candidate,time_basis="пожелание владельца" if preferred else "по записям дневника")
    return plan
