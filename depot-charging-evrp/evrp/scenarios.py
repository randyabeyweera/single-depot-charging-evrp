"""Scenarios S1 to S5 (Table 6)."""

from .parameters import BASE


def scenario(s, extra=0, case=None):
    """Return the values of a scenario in kWh, km, kg, h and LKR."""
    b = dict(BASE)
    case = dict(case or {})
    en = case.pop("energy", 1.0)
    b.update(case)
    p = dict(
        s=s,
        extra=extra,
        ev=s != "S1",
        load=b["load_min"] / 60,
        Tw=b["work_h"],
        TN=b["night_h"],
        wage=b["wage"],
        Tpay=b["min_paid_h"],
        scc=b["scc"],
    )
    if s == "S1":
        p.update(
            Q=b["ice_Q"],
            u0=b["f0"],
            u1=b["f1"],
            aux=0.0,
            idle=b["f_idle"] * b["load_min"] / 60,
            F=b["ice_F"],
            bat=0.0,
            wear=0.0,
            maint=b["ice_maint"],
            price=b["diesel"],
            phi=b["phi_F"],
        )
        return p
    B = b["battery"] + extra
    dc = s == "S4"
    p.update(
        Q=b["ev_Q"] - b["kg_per_kwh"] * extra,
        u0=en * (b["e0"] + b["kg_per_kwh"] * b["e1"] * extra),
        u1=en * b["e1"],
        aux=en * b["aux_kw"],
        idle=0.0,
        F=b["ev_F"],
        bat=b["bat_day"] * B / b["battery"],
        wear=b["wear_dc"] if dc else b["wear_ac"],
        maint=b["ev_maint"],
        B=B,
        Bu=b["usable"] * B,
        mu=b["margin"],
        plug=b["plug_min"] / 60,
        eta=b["eta"],
        day=s in ("S3", "S4"),
        price_day=b["day_price"],
        price=b["night_price"],
        phi=b["phi_E"],
        kw=b["dc_kw"] if dc else b["ac_kw"],
        charger=(b["charger_dc"] + b["demand"] * b["dc_kw"])
        if dc
        else (b["charger_ac"] + b["demand"] * b["ac_kw"]),
    )
    if dc:  # constant power to 80% of the battery, then the tail
        p["p1"] = b["dc_kw"] * b["eta"]
        p["kink"] = (b["dc_bulk_share"] - (1 - b["usable"])) * B
        p["p2"] = (1 - b["dc_bulk_share"]) * B / (b["dc_tail_min"] / 60)
    else:
        p["p1"] = p["p2"] = b["ac_kw"] * b["eta"]
        p["kink"] = p["Bu"]
    return p
