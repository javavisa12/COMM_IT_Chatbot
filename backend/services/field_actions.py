"""Field-technician writes to Maximo: labour hours, materials used, meter readings,
failure codes.

Each write goes to one record's own href (POST + x-method-override: PATCH,
patchtype MERGE), the same way approve_work_order does, and reads the record
back afterwards so the chat shows what actually changed in Maximo.

Labour is created as its own MXAPILABTRANS record (refwo = the work order):
the labtrans child of MXAPIWODETAIL is accepted but silently ignored here.
Materials and failure reports are children of MXAPIWODETAIL; meter readings are
written to the asset's assetmeter rows through MXAPIASSET.

Maximo can answer 200 and change nothing, so every write is read back and a
write that left no trace is reported as a failure, never as done.

Every function returns a dict with "success" and "message"; Maximo's own error
text is passed through when it refuses a write.
"""

import datetime as dt

import requests

import maximo_service as ms

WO_SELECT = ("workorderid,wonum,siteid,status,description,assetnum,location,failurecode,"
             "problemcode,actlabhrs,actmatcost,chargestore")
ACTUALS_BLOCKED = {"CLOSE", "CAN"}   # internal statuses that take no more actuals
MAX_HOURS = 24


def _now():
    return dt.datetime.now().astimezone().replace(microsecond=0)


def _fail(message, **extra):
    return {"success": False, "message": message, **extra}


def _patch(href, payload):
    """Merge `payload` into one record. Returns (ok, error_text)."""
    response = requests.post(
        href,
        headers={**ms.HEADERS, "x-method-override": "PATCH", "patchtype": "MERGE",
                 "Content-Type": "application/json"},
        json=payload,
        verify=ms.VERIFY_SSL,
        timeout=60,
    )
    if response.ok:
        return True, None
    return False, ms._maximo_error_message(response)


def _read(href, select):
    response = requests.get(f"{href}?lean=1&oslc.select={select}", headers=ms.HEADERS,
                            verify=ms.VERIFY_SSL, timeout=60)
    return response.json() if response.ok else {}


def _one(object_name, where, select):
    members = ms.get_object(object_name, where=where, select=select, page_size=2).get("member", [])
    return members[0] if len(members) == 1 else None


def _child_count(href, child, key):
    return len(_read(href, f"{child}{{{key}}}").get(child) or [])


def _same_number(a, b):
    try:
        return abs(float(str(a).replace(",", "")) - float(str(b).replace(",", ""))) < 1e-6
    except (TypeError, ValueError):
        return False


# ------------------------------------------------------------------ work orders

def work_order_for_actuals(wonum, siteid=None, charges=False):
    """(record, problem) for a work order that can take labour / materials / failure codes.

    charges=True (labour, materials): the work order must also have Accepts Charges
    (chargestore) switched on, or Maximo refuses with BMXAA4599E.
    """
    record, problem = ms.find_work_order(wonum, siteid, select=WO_SELECT)
    if problem:
        return None, problem
    if ms.internal_wo_status(record.get("status")) in ACTUALS_BLOCKED:
        return record, (f"Work order {record['wonum']} is {ms.wo_status_label(record.get('status'))} – "
                        "Maximo does not take actuals or failure codes on it any more.")
    if charges and record.get("chargestore") is False:
        return record, (f"Work order {record['wonum']} does not accept charges, so Maximo will not take "
                        "labour or materials on it. Tick **Accepts Charges?** on the work order in Maximo "
                        "(Work Order tab), then try again.")
    return record, None


def _detail_href(record):
    """The MXAPIWODETAIL href of a work order (it carries labtrans / matusetrans / failurereport)."""
    detail = _one("MXAPIWODETAIL", f'wonum="{record["wonum"]}" and siteid="{record["siteid"]}"',
                  "wonum,siteid")
    if not detail or not detail.get("href"):
        raise RuntimeError(f"Could not open work order {record['wonum']} at {record['siteid']} for actuals.")
    return detail["href"]


LABTRANS_FIELDS = "labtransid,refwo,siteid,laborcode,craft,regularhrs,transtype,startdate,genapprservreceipt"


def default_craft(laborcode):
    """The labour record's default craft (Maximo needs one on every labour transaction)."""
    rows = ms.get_object("MXAPILABORCRAFTRATE", where=f'laborcode="{laborcode}"',
                         select="laborcode,craft,defaultcraft", page_size=20).get("member", [])
    for row in rows:
        if row.get("defaultcraft"):
            return row.get("craft")
    return rows[0].get("craft") if len(rows) == 1 else None


def _labtrans_ids(wonum, siteid, laborcode):
    rows = ms.get_object("MXAPILABTRANS",
                         where=f'refwo="{wonum}" and siteid="{siteid}" and laborcode="{laborcode}"',
                         select="labtransid", page_size=100).get("member", [])
    return {row.get("labtransid") for row in rows}


def _create(object_name, payload, properties):
    """POST a new record; returns (ok, created record or {}, error_text)."""
    response = requests.post(
        f"{ms.BASE_URL}/api/os/{object_name.lower()}",
        headers={**ms.HEADERS, "Content-Type": "application/json", "properties": properties},
        params={"lean": "1"},
        json=payload,
        verify=ms.VERIFY_SSL,
        timeout=60,
    )
    if not response.ok:
        return False, {}, ms._maximo_error_message(response)
    try:
        body = response.json()
    except ValueError:
        body = {}
    return True, body if isinstance(body, dict) else {}, None


def report_labor(wonum, laborcode, hours, siteid=None, craft=None, startdate=None):
    """Add a labour actual to a work order: a new MXAPILABTRANS record pointing at it (refwo).

    The labtrans child of MXAPIWODETAIL is silently ignored on this system, so the
    transaction is created directly, then looked up again to prove it exists.
    """
    ms._validate_identifier(str(laborcode))
    laborcode = str(laborcode).upper()
    hours = float(hours)
    if not 0 < hours <= MAX_HOURS:
        return _fail(f"Hours must be more than 0 and at most {MAX_HOURS}.")
    record, problem = work_order_for_actuals(wonum, siteid, charges=True)
    if problem:
        return _fail(problem)
    if craft:
        ms._validate_identifier(str(craft))
        craft = str(craft).upper()
    else:
        craft = default_craft(laborcode)
    base = {"wonum": record["wonum"], "siteid": record["siteid"], "laborcode": laborcode, "hours": hours,
            "craft": craft, "actlabhrs_before": record.get("actlabhrs")}
    if not craft:
        return _fail(f"Labour {laborcode} has no default craft in Maximo. Say which craft, e.g. \"craft MECH\".",
                     **base)
    start = startdate or (_now() - dt.timedelta(hours=hours)).isoformat()
    before = _labtrans_ids(record["wonum"], record["siteid"], laborcode)
    payload = {"refwo": record["wonum"], "siteid": record["siteid"], "laborcode": laborcode, "craft": craft,
               "regularhrs": hours, "transtype": "WORK", "startdate": start}
    ok, created, error = _create("MXAPILABTRANS", payload, LABTRANS_FIELDS)
    if not ok:
        return _fail(f"Maximo refused the labour entry: {error}", **base)
    new_ids = _labtrans_ids(record["wonum"], record["siteid"], laborcode) - before
    labtransid = created.get("labtransid") or (min(new_ids) if new_ids else None)
    if not new_ids and not created.get("labtransid"):
        return _fail("Maximo accepted the request but no labour transaction appeared on the work order. "
                     "Nothing was recorded.", **base)
    after = _read(record["href"], "actlabhrs").get("actlabhrs")
    message = f"Labour reported (transaction {labtransid})." if labtransid else "Labour reported."
    if created.get("genapprservreceipt") is False:
        message += " It is waiting for approval, so the work order's actual hours change once it is approved."
    return {**base, "success": True, "labtransid": labtransid, "actlabhrs_after": after, "message": message}


def record_material(wonum, itemnum, quantity, siteid=None, storeloc=None):
    """Issue an item to a work order (MATUSETRANS, issue type ISSUE)."""
    ms._validate_identifier(str(itemnum))
    quantity = float(quantity)
    if quantity <= 0:
        return _fail("Quantity must be more than 0.")
    record, problem = work_order_for_actuals(wonum, siteid, charges=True)
    if problem:
        return _fail(problem)
    href = _detail_href(record)
    row = {"itemnum": str(itemnum).upper(), "positivequantity": quantity, "issuetype": "ISSUE",
           "siteid": record["siteid"]}
    if storeloc:
        ms._validate_identifier(str(storeloc))
        row["storeloc"] = str(storeloc).upper()
    before = _child_count(href, "matusetrans", "matusetransid")
    ok, error = _patch(href, {"matusetrans": [row]})
    base = {"wonum": record["wonum"], "siteid": record["siteid"], "itemnum": row["itemnum"], "quantity": quantity,
            "storeloc": row.get("storeloc"), "actmatcost_before": record.get("actmatcost")}
    if not ok:
        return _fail(f"Maximo refused the material issue: {error}", **base)
    if _child_count(href, "matusetrans", "matusetransid") <= before:
        return _fail("Maximo accepted the request but no material line appeared on the work order. "
                     "Nothing was recorded.", **base)
    after = _read(href, "actmatcost").get("actmatcost")
    return {**base, "success": True, "actmatcost_after": after, "message": "Material recorded."}


def record_failure_report(wonum, problem, cause=None, remedy=None, failurecode=None, siteid=None,
                          complete=False):
    """Set problem / cause / remedy codes on a work order, and optionally complete it."""
    codes = {"PROBLEM": problem, "CAUSE": cause, "REMEDY": remedy}
    for value in [failurecode, *codes.values()]:
        if value:
            ms._validate_identifier(str(value))
    record, issue = work_order_for_actuals(wonum, siteid)
    if issue:
        return _fail(issue)
    failure_class = (failurecode or record.get("failurecode") or "").upper()
    if not failure_class:
        return _fail(f"Work order {record['wonum']} has no failure class. Say which one, e.g. "
                     f"\"failure class PUMPS\".")
    href = _detail_href(record)
    payload = {"failurecode": failure_class, "problemcode": str(problem).upper(),
               "failurereport": [{"failurecode": str(code).upper(), "type": kind}
                                 for kind, code in codes.items() if code]}
    ok, error = _patch(href, payload)
    base = {"wonum": record["wonum"], "siteid": record["siteid"], "failurecode": failure_class,
            **{kind.lower(): (str(code).upper() if code else None) for kind, code in codes.items()}}
    if not ok:
        return _fail(f"Maximo refused the failure codes: {error}", **base)
    saved = _read(href, "problemcode,failurereport{failurecode,type}")
    saved_codes = {(r.get("type"), (r.get("failurecode") or "").upper()) for r in saved.get("failurereport") or []}
    missing = [f"{kind.lower()} {str(code).upper()}" for kind, code in codes.items()
               if code and (kind, str(code).upper()) not in saved_codes]
    if (saved.get("problemcode") or "").upper() != str(problem).upper() or missing:
        return _fail("Maximo accepted the request but the failure codes did not stick"
                     + (f" (missing: {', '.join(missing)})" if missing else "") + ". Nothing was completed.",
                     **base)
    result = {**base, "success": True, "status": record.get("status"), "message": "Failure codes recorded."}
    if complete:
        ok, error = _patch(record["href"], {"status": "COMP", "statusiface": True})
        if not ok:
            return {**result, "success": False,
                    "message": f"Failure codes recorded, but Maximo did not complete the work order: {error}"}
        result.update(previous_status=record.get("status"), status="COMP",
                      message="Failure codes recorded and work order completed.")
    return result


# ---------------------------------------------------------------------- meters

ASSET_METER_SELECT = "assetmeter{metername,active,lastreading,lastreadingdate,measureunitid}"


def asset_meters(assetnum, siteid=None):
    """(asset record with its meters, problem)."""
    ms._validate_identifier(str(assetnum))
    where = f'assetnum="{str(assetnum).upper()}"'
    if siteid:
        ms._validate_identifier(str(siteid))
        where += f' and siteid="{str(siteid).upper()}"'
    members = ms.get_object("MXAPIASSET", where=where, select="assetnum,siteid,description",
                            page_size=10).get("member", [])
    if not members:
        return None, f"Asset {assetnum} was not found" + (f" at site {str(siteid).upper()}." if siteid else ".")
    if len(members) > 1:
        sites = ", ".join(sorted({m.get("siteid") or "?" for m in members}))
        return None, f"Asset {assetnum} exists at more than one site ({sites}). Say which one."
    asset = members[0]
    # Nested selects are read from the record's own href (get_object only takes plain fields).
    asset["assetmeter"] = _read(asset["href"], ASSET_METER_SELECT).get("assetmeter") or []
    if not [m for m in asset.get("assetmeter") or [] if m.get("active", True)]:
        return asset, f"Asset {asset['assetnum']} has no active meters."
    return asset, None


def pick_meter(asset, metername=None):
    """(meter row, problem): the named meter, or the only active one when none was named."""
    meters = [m for m in asset.get("assetmeter") or [] if m.get("active", True)]
    names = ", ".join(sorted(m.get("metername", "?") for m in meters))
    if metername:
        for meter in meters:
            if (meter.get("metername") or "").upper() == str(metername).upper():
                return meter, None
        return None, f"Asset {asset['assetnum']} has no active meter {str(metername).upper()}. Its meters: {names}."
    if len(meters) == 1:
        return meters[0], None
    return None, f"Which meter? Asset {asset['assetnum']} has: {names}."


def record_meter_reading(assetnum, reading, metername=None, siteid=None, readingdate=None):
    """Enter a new reading on one of an asset's meters."""
    asset, problem = asset_meters(assetnum, siteid)
    if problem:
        return _fail(problem)
    meter, problem = pick_meter(asset, metername)
    if problem:
        return _fail(problem)
    row = {"metername": meter["metername"], "newreading": str(reading),
           "newreadingdate": readingdate or _now().isoformat()}
    ok, error = _patch(asset["href"], {"assetmeter": [row]})
    base = {"assetnum": asset["assetnum"], "siteid": asset["siteid"], "metername": meter["metername"],
            "reading": str(reading), "previous_reading": meter.get("lastreading"),
            "unit": meter.get("measureunitid")}
    if not ok:
        return _fail(f"Maximo refused the meter reading: {error}", **base)
    after = _read(asset["href"], "assetmeter{metername,lastreading}").get("assetmeter") or []
    now = next((m.get("lastreading") for m in after if m.get("metername") == meter["metername"]), None)
    if not _same_number(now, reading):
        return _fail(f"Maximo accepted the request but meter {meter['metername']} still reads {now}. "
                     "The reading was not recorded.", **base, last_reading_now=now)
    return {**base, "success": True, "last_reading_now": now, "message": "Meter reading entered."}
