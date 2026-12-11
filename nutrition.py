"""Planning arithmetic. Predictions, prescribed targets and actual intake stay distinct."""
from datetime import time
import math
import re


# Health Canada, Dietary reference intakes tables, adult maintenance EER (19+).
# Coefficients: intercept, age in years, height in cm, weight in kg.
EER = {
    "male": {"inactive":(753.07,-10.83,6.50,14.10), "low":(581.47,-10.83,8.30,14.94),
             "active":(1004.82,-10.83,6.52,15.91), "very":(-517.88,-10.83,15.61,19.11)},
    "female": {"inactive":(584.90,-7.01,5.72,11.71), "low":(575.77,-7.01,6.60,12.14),
               "active":(710.25,-7.01,6.54,12.34), "very":(511.83,-7.01,9.07,12.56)},
}


def clock(s):
    if not isinstance(s,str) or not re.fullmatch(r"\d{2}:\d{2}",s):
        raise ValueError("Для времени нужен формат ЧЧ:ММ.")
    return time.fromisoformat(s)


def positive(x):
    return type(x) in (int,float) and math.isfinite(x) and x>0


def energy_target(plan):
    mode = plan.get("mode")
    if mode=="review":
        return None
    if mode=="clinician":
        lo,hi = plan.get("kcal_min"),plan.get("kcal_max")
        if not positive(lo) or not positive(hi) or lo>hi or not plan.get("source"):
            raise ValueError("Для назначенной цели нужны диапазон и источник назначения.")
        return lo,hi
    if mode!="maintenance" or plan.get("routine_adult") is not True:
        raise ValueError("Для самостоятельной оценки подтвердите обычный взрослый режим поддержания веса.")
    age,cm,kg = (plan.get(k) for k in ("age","height_cm","weight_kg"))
    if not all(positive(x) for x in (age,cm,kg)) or age<19:
        raise ValueError("Формула применима с 19 лет при известных росте и весе.")
    try:
        a,b,c,d = EER[plan["sex"]][plan["activity"]]
    except KeyError as exc:
        raise ValueError("Уточните пол для формулы и категорию активности.") from exc
    estimate = a+b*age+c*cm+d*kg
    if estimate<100:
        raise ValueError("Проверьте исходные данные и единицы измерения.")
    rounded = round(estimate/50)*50
    return rounded,rounded


def validate_plan(p):
    energy_target(p)
    slots = p.get("slots",[])
    if not isinstance(slots,list):
        raise ValueError("Проверьте список приёмов пищи.")
    previous = None
    names = set()
    for s in slots:
        start,end = clock(s["from"]),clock(s["to"])
        if end<start or (previous and start<=previous) or not s.get("name") or s["name"] in names:
            raise ValueError("Укажите разные названия и непересекающиеся окна приёмов по времени.")
        previous = end
        names.add(s["name"])
        if not positive(s.get("share",1)):
            raise ValueError("Вес порции в распорядке должен быть положительным.")
        if "kcal_min" in s or "kcal_max" in s:
            if not positive(s.get("kcal_min")) or not positive(s.get("kcal_max")) or s["kcal_min"]>s["kcal_max"]:
                raise ValueError("Проверьте диапазон калорий приёма пищи.")


def next_meal(entries, date_str, now, complete=False):
    clock(now)
    plans = [e for e in entries if e["kind"]=="nutrition" and e["date"]<=date_str]
    meals = [e["data"] for e in entries if e["kind"]=="meal" and e["date"]==date_str
             and e["data"]["status"]=="съедено"]
    used = (sum(m["kcal_min"] for m in meals),sum(m["kcal_max"] for m in meals))
    result = {"logged_kcal":used,"logged_meals":len(meals),"all_intake_reported":complete}
    if not plans:
        return dict(result,status="уточнить профиль и дневную цель")
    p = max(enumerate(plans),key=lambda pair:(pair[1]["date"],pair[0]))[1]["data"]
    target = energy_target(p)
    if target is None:
        return dict(result,status="нужен индивидуальный план специалиста")
    remaining = (target[0]-used[1],target[1]-used[0])
    result.update(target_kcal=target,remaining_from_log=remaining,target_type=p["mode"])
    slots = p.get("slots",[])
    eaten_slots = {m.get("slot") for m in meals}
    future = [s for s in slots if s["to"]>=now and s["name"] not in eaten_slots]
    if not future:
        return dict(result,status="уточнить следующее удобное время")
    slot = future[0]
    result.update(slot=slot["name"],local_window=[max(now,slot["from"]),slot["to"]])
    if "kcal_min" in slot:
        return dict(result,next_kcal=(slot["kcal_min"],slot["kcal_max"]),basis="согласованный диапазон порции")
    if p["mode"]=="clinician" and not p.get("flexible_split"):
        return dict(result,status="уточнить распределение калорий по назначенному плану")
    weight = slot.get("share",1)
    fraction = weight/sum(s.get("share",1) for s in slots)
    typical = (target[0]*fraction,target[1]*fraction)
    # The person's ordinary share anchors the suggestion. Large discrepancies trigger
    # a portion review instead of a catch-up meal or compensation by restricting food.
    basis = "обычная доля по согласованному распорядку"
    bounds = typical
    if complete:
        share = weight/sum(s.get("share",1) for s in future)
        allocated = (remaining[0]*share,remaining[1]*share)
        if allocated[0]>=typical[0]*.75 and allocated[1]<=typical[1]*1.25:
            bounds,basis = allocated,"остаток по подтверждённому дневнику и доли предстоящих приёмов"
        else:
            result["review"] = "уточнить порции, голод и планы до конца дня"
    return dict(result,next_kcal=[math.floor(bounds[0]/25)*25,math.ceil(bounds[1]/25)*25],basis=basis)
