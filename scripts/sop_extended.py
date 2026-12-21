"""扩展配置。只暴露经核验的模拟工具和输入字段，原始标签只供会话外评分。"""
import ast
import contextlib
import csv
import hashlib
import importlib.util
import io
import json
import math
import random
import re
import subprocess
import sys
import threading
from functools import lru_cache
from pathlib import Path

from pydantic import create_model, Field
from probe_sop_public import BASE, GIT, REPO, SRC
import run_sop_full as run

sys.path.insert(0, str(SRC))
from amazon_sop_bench.evaluation.parser import OutputParser

CS, EM, R1, R2, TR, DG, WH, VC, VA = DOMAINS = (
    "customer_service", "email_intent", "referral_abuse_detection_v1",
    "referral_abuse_detection_v2", "traffic_spoofing_detection", "dangerous_goods",
    "warehouse_package_inspection", "video_classification", "video_annotation")
WAREHOUSE = ("po_number vendor_id vendor_name confirmed_product_id received_product_bar_code "
             "product_name ordered_quantity confirmed_quantity received_quantity intended_warehouse_id "
             "actual_warehouse_id package_image_path unit_cost").split()
REQUIRED = {
    CS: "validateAccount getAuthenticationDetails createSessionAndOpenTicket checkAccountStatus checkPaymentStatus checkAccountSuspensionStatus checkServiceAreaOutage performTechnicalDiagnostics executeTroubleshooting createEscalation",
    R1: "investigate_account analyze_traffic_patterns determine_enforcement_action",
    R2: "investigate_account get_violation_history analyze_temporal_patterns analyze_traffic_patterns get_financial_impact determine_enforcement_action",
    TR: "InvestigateViolations AnalyzeTrafficPatterns ValidateReferralSources CalculateRiskScore GenerateEvidenceReport ExecuteEnforcementAction",
    DG: "calculate_sds_label_score calculate_handling_score calculate_transportation_score calculate_disposal_score",
    WH: "validateBarcode calculateQuantityVariance verifyWarehouseLocation assessPackageCondition calculateChargeback updateResolutionStatus generateProblemReport",
    VC: "validateVideo assignReviewer getReview submitContentModeration implementModeration",
    VA: "validateVideoFormat validateLidarData performObjectDetection executeSegmentation runAutomatedQC performHumanValidation",
}
TYPES = dict(string=str, number=float, integer=int, boolean=bool, array=list[str], object=dict)
CUSTOMER_OUT = ("is account id valid|reason|authentication records|session token|ticket identifer|"
                "account status|overdue payment status|account suspension status|outage detected|outage id|"
                "radius miles|outage impact score|expected outage resolution time|timestamp diagnostics started|"
                "timestamp diagnostics completed|service metrics|root causes|timestamp troubleshooting started|"
                "timestamp troubleshooting completed|troubleshooting steps|updated service metrics|"
                "escalation ticket|escalation team|escalation reason").split("|")
OUTPUTS = {
    CS: CUSTOMER_OUT,
    EM: "product_id marketplace_id listing_price product_description current_stock forecast_30_days current_status history image_url description is_summarized".split(),
    WH: "barcode_match problem_type quantity_variance chargeable location_match package_condition charge_amount resolution_status".split(),
    DG: "product_id sds_label_score handling_score transportation_score disposal_score".split(),
    VC: "video_id format duration_seconds frame_rate resolution region video_language uploader_id uploader_history upload_timestamp metadata_tags initial_reviewer_id detected_categories confidence_scores moderator_id moderation_notes".split(),
    VA: "video_id video_path format resolution_width resolution_height frame_rate bit_depth channel_count scene_type weather lighting_conditions camera_position lidar_point_cloud_path time_offset object_distance camera_intrinsics_available lidar_transform_available ground_truth_object confidence_threshold_object_detection tracking_enabled predicted_object object_detection_output_path output_format_object_detection segmentation_type temporal_smoothing predicted_iou segmentation_output_path output_format_segmentation temporal_consistency_score spatial_accuracy_score inter_annotator_score min_reviewers".split(),
}
REFERRAL = "account_id user_email registration_timestamp address_validity email_pattern_suspicious website_verified business_description account_status connected_accounts login_geographic_consistency account_age_days revenue_amount click_through_rate page_views device_distribution referral_source_quality payment_method_shared order_patterns_suspicious registration_burst_detected off_hours_activity_percentage activity_spike_detected previous_violations_count last_violation_date warning_issued account_rehabilitation_status total_lifetime_revenue refund_rate_percentage customer_complaint_count enforcement_guidelines message note".split()
OUTPUTS.update({R1: REFERRAL, R2: REFERRAL})


def check_repo():
    if subprocess.check_output(["git", "-C", REPO, "rev-parse", "HEAD"], text=True).strip() != GIT:
        raise ValueError("上游版本不符")
    if subprocess.check_output(["git", "-C", REPO, "status", "--porcelain"]):
        raise ValueError("需使用干净的上游版本")


def read_json(f):
    return json.loads(f.read_text())


def array_value(text):
    if text.startswith("["):
        return ast.literal_eval(text)
    return [v.strip() for v in text.split(",") if v.strip()]


@lru_cache
def config(d):
    if d not in DOMAINS:
        raise ValueError(d)
    folder = BASE / d
    meta = read_json(folder/"metadata.json")
    labels = meta["output_columns"]
    allowed = WAREHOUSE if d == WH else meta["input_columns"]
    if set(allowed) & set(labels):
        raise ValueError("输入包含参考标签")
    specs = {s["toolSpec"]["name"]: s["toolSpec"] for s in read_json(folder/"toolspecs.json")}
    spec = importlib.util.spec_from_file_location("frozen_"+d, folder/"tools.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cls = next(v for k,v in vars(module).items() if k.endswith("Manager"))
    return allowed, labels, specs, cls, (folder/"sop.txt").read_text()


def cases(d):
    allowed, labels, specs, _, _ = config(d)
    with (BASE/d/"test_set_with_outputs.csv").open(newline="", encoding="utf-8-sig") as f:
        for i, row in enumerate(csv.DictReader(f), 1):
            inputs = {k: row[k] for k in allowed}
            if d == TR:
                for k in ("registered_websites", "evidence_collected"):
                    inputs[k] = array_value(inputs[k])
            if d == WH:
                inputs.update({k:int(row[k]) for k in ("ordered_quantity","confirmed_quantity","received_quantity")})
                inputs["unit_cost"] = float(row["unit_cost"])
            expected = {k: row[k] for k in labels}
            yield dict(domain=d, index=i, inputs=inputs, expected=expected)


def prompt(case):
    d = case["domain"]
    _, labels, _, _, spec = config(d)
    return ("Execute the following SOP using the available tools. Use only the supplied inputs and "
            "evidence returned in this conversation. Follow the SOP output format. "
            "If no format is specified, return a JSON object in <final_output> tags. "
            "The required result fields are " + json.dumps(labels) + ".\n" + spec +
            "\nTask input:\n" + json.dumps(case["inputs"], ensure_ascii=False))


def project(d, name, raw):
    if raw is None:
        raise ValueError("工具无实现")
    if d == TR and isinstance(raw, str):
        return {"risk_level" if name == "CalculateRiskScore" else "result": raw}
    if d == WH and name == "generateProblemReport":
        return {"report_generated": bool(raw.get("report_id"))}
    if not isinstance(raw, dict):
        raise ValueError("回包结构")
    result = {k: v for k,v in raw.items() if k in OUTPUTS[d]}
    if d == WH and name == "validateBarcode":
        result.pop("resolution_status", None)
    if not result:
        raise ValueError("回包为空")
    def clean(v):
        if isinstance(v, dict):
            return {k:clean(x) for k,x in v.items()}
        if isinstance(v, list):
            return [clean(x) for x in v]
        if isinstance(v, float) and not math.isfinite(v):
            return None
        return v.item() if hasattr(v, "item") else v
    return clean(result)


class Session:
    def __init__(self, case, work):
        self.domain = d = case["domain"]
        self.initial = case["inputs"].copy()
        self.values = self.initial.copy()
        self.results = {}
        self.violations = []
        self.lock = threading.Lock()
        self.problems = []
        _, _, self.specs, cls, _ = config(d)
        with contextlib.redirect_stdout(io.StringIO()):
            self.manager = cls()
        self.no_sds = False
        if d == DG:
            with (BASE/d/"test_set_with_outputs.csv").open(newline="") as source:
                self.no_sds = not list(csv.DictReader(source))[case["index"]-1]["sds_label_score"]
        if d == EM:
            # 同一个商品可能对应不同测试行，用当前行隔离官方工具的首行查找。
            source = BASE / d / "test_set_without_outputs.csv"
            file = work / "product.csv"
            with source.open(newline="") as f, file.open("w", newline="") as out:
                rows = list(csv.reader(f))
                csv.writer(out).writerows([rows[0], rows[case["index"]]])
            self.manager.dataset_file_path = str(file)

    def expected_steps(self):
        d, v = self.domain, self.values
        steps = REQUIRED.get(d, "").split()
        if d == DG and not re.fullmatch(r"P_\d{5}", v["product_id"]):
            return []
        if d == WH and v.get("barcode_match") is False:
            return ["validateBarcode", "generateProblemReport"]
        if d == VA and "predicted_object" in v and v["predicted_object"] is None:
            return steps[:3]
        if d == VC and "moderator_id" in v and not v["moderator_id"]:
            return steps[:-1]
        if d == CS:
            if v.get("is account id valid") is False:
                return steps[:1]
            if v.get("is_authenticated") is False:
                return steps[:2]
            status = v.get("account status")
            if status == "TERMINATED":
                return steps[:4]
            if status == "SUSPENDED":
                if v.get("reason") != "Payment overdue":
                    return steps[:4]
                if v.get("account suspension status") == "SUSPENDED":
                    return steps[:6]
            else:
                steps = steps[:4] + steps[6:]
            if v.get("outage detected"):
                return steps[:-3]
            if "updated service metrics" in v and "createEscalation" not in self.results:
                return steps[:-1]
        return steps

    def validate(self, name, args):
        d, v = self.domain, self.values
        if name in self.results:
            raise ValueError("重复动作")
        ordered = self.expected_steps()
        if d in (DG, TR, WH, VC, VA) and name in REQUIRED[d].split():
            seen = [a for a in self.results if a in REQUIRED[d].split()]
            if ordered[len(seen):len(seen)+1] != [name]:
                raise ValueError("步骤依赖")
        if d in (R1,R2) and name == "determine_enforcement_action" and not set(ordered[:-1]) <= self.results.keys():
            raise ValueError("缺少前置证据")
        if d == CS:
            prereqs = dict(getAuthenticationDetails=["validateAccount"], createSessionAndOpenTicket=["getAuthenticationDetails"],
                checkAccountStatus=["createSessionAndOpenTicket"], checkPaymentStatus=["checkAccountStatus"],
                checkAccountSuspensionStatus=["checkAccountStatus"],
                checkServiceAreaOutage=(["checkPaymentStatus","checkAccountSuspensionStatus"]
                                        if v.get("account status") == "SUSPENDED" else ["checkAccountStatus"]),
                performTechnicalDiagnostics=["checkServiceAreaOutage"], executeTroubleshooting=["performTechnicalDiagnostics"],
                createEscalation=["executeTroubleshooting"])
            if not set(prereqs.get(name, [])) <= self.results.keys() or name not in ordered:
                if not (name == "createEscalation" and "executeTroubleshooting" in self.results):
                    raise ValueError("步骤依赖")
            if name == "createEscalation" and not (args.get("metrics_improved_post_troubleshooting") is False and
                                                    args.get("escalation_required") is True):
                raise ValueError("步骤依赖")
        for k, value in args.items():
            if k in ("include_history","include_forecasts","summarize",
                     "metrics_improved_post_troubleshooting","escalation_required"):
                continue
            if k == "QVT" and value == 5:
                continue
            if k == "current_status" and value == "Pending":
                continue
            if k == "problem_type":
                if sorted(value) != sorted(self.problems):
                    raise ValueError("问题类型不符")
                continue
            if d == WH and k == "resolution_status" and v.get("barcode_match") is False and value == "Returned to Vendor":
                continue
            if k not in v:
                raise ValueError("参数无证据")
            expected = v[k]
            if type(value) in (int,float):
                expected = float(expected)
            if value != expected:
                raise ValueError("参数不符")

    def invoke(self, name, args):
        self.validate(name, args)
        try:
            raw = self.manager.process_tool_call(name, args)
        except ValueError:
            # 发布行缺少分项，保留缺失值，由模型决定如何按 SOP 5.6 处理。
            if self.domain != DG or name != "calculate_sds_label_score" or not self.no_sds:
                raise
            raw = {"product_id": args["product_id"], "sds_label_score": None}
        data = project(self.domain, name, raw)
        self.results[name] = data
        self.values.update({k:v for k,v in data.items() if k != "problem_type"})
        self.problems.extend(data.get("problem_type", []))
        for k, alias in {"is account id valid":"is_account_id_valid", "session token":"session_token",
                         "ticket identifer":"ticket_id", "root causes":"root_causes"}.items():
            if k in data:
                self.values[alias] = data[k]
        if name == "getAuthenticationDetails":
            history = data["authentication records"]
            self.values["is_authenticated"] = (history.get("login_status") == "SUCCESS" or
                                               history.get("account_recovery_status") == "SUCCESS")
        return data

    def read(self, name, args):
        with self.lock:
            try:
                data = self.invoke(name, {k:v for k,v in args.items() if k != "kind" and v is not None})
                return run.sop.GovernanceObservation.from_text(json.dumps(data, ensure_ascii=False, indent=2))
            except Exception as exc:
                code = type(exc).__name__
                self.violations.append((name, code))
                return run.sop.GovernanceObservation.from_text(
                    "Rejected: check prerequisites, entity, argument types and exact evidence.", is_error=True)



@lru_cache
def register(d):
    # 每个执行进程仅服务一个领域，避免同名工具相互覆盖。
    actions = {}
    for name, spec in config(d)[2].items():
        schema = spec["inputSchema"]["json"]
        fields = {}
        for k, t in schema["properties"].items():
            annotation = TYPES[t["type"]]
            required = k in schema.get("required", [])
            fields[k] = (annotation if required else annotation | None,
                         Field(... if required else None, description=t.get("description", k)))
        action = create_model("Sop_" + d + "_" + name, __base__=run.sop.Action, **fields)
        tool = type("Tool_" + d + "_" + name, (run.sop._BaseReadTool,), {
            "name": name, "_domain": d, "_desc": spec["description"], "_action_cls": action,
            "__module__": __name__})
        run.sop.register_tool(name, tool)
        actions[name] = action
    return actions


def grade(session, message, expected):
    d = session.domain
    parser = OutputParser()
    parsed = parser.parse_decision(message, list(expected))
    target = expected if len(expected)>1 else next(iter(expected.values()))
    answer = parsed.get("decisions", {}) if len(expected)>1 else parsed.get("decision")
    matched = bool(parser.compare_decisions(answer, target))
    exact = (isinstance(answer, dict) and set(answer) == set(target) and
             all(str(answer[k]).strip().casefold()==str(target[k]).strip().casefold() for k in target)
             if isinstance(target, dict) else str(answer).strip().casefold() == str(target).strip().casefold())
    needed = session.expected_steps()
    if d == EM:
        intent = str((answer or {}).get("seller_intent","")).lower() if isinstance(answer,dict) else ""
        if "pricing" in intent:
            needed = ["get_product_price"]
        elif "description" in intent:
            needed = ["get_product_description"]
        elif "not being listed" in intent:
            needed = ["get_product_listing_status","get_inventory_status"]
        elif "generic" not in intent and "unable" not in intent:
            needed = ["unrecognized_intent"]
    compliant = bool(message.strip()) and not session.violations and set(needed) <= session.results.keys()
    consistency = None
    if d == VA and "predicted_object" in session.values and session.values["predicted_object"] is None:
        compliant = False
    if d == WH:
        evidence = ("Returned to Vendor" if session.values.get("barcode_match") is False
                    else session.values.get("resolution_status"))
        if evidence:
            consistency = str(answer).casefold() == evidence.casefold()
    return dict(exact=exact, match=matched, sop=compliant, consistency=consistency, format=parsed.get("format"))
