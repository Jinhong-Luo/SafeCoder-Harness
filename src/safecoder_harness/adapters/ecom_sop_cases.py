"""SOP-Bench 的输入投影、工具回包白名单及新增样本抽取。"""

import csv
import hashlib
import io
import json
from pathlib import Path

KYB = "know_your_business"
CF = "content_flagging"
OF = "order_fulfillment"
KEYS = {KYB: ("business_id",), CF: ("content_id", "userid"), OF: ("order_id", "product_id", "customer_id")}
LABELS = {KYB: "escalation_status", CF: "final_decision", OF: "expected_output"}
INPUTS = {
    KYB: (
        "business_id business_name business_website business_address business_email business_type "
        "registration_number business_registration_state license_number tax_id registration_status "
        "license_expiry_date ubo_list sanction_check_status pep_status bank_account_number "
        "banking_institution bank_account_type bank_verification_status offshore_jurisdiction_flag "
        "shell_company_suspected ownership_layer_count risk_score date_of_entry"
    ),
    CF: (
        "content_id userid Latitude Longitude device_type os browser PrimaryViolationType "
        "SecondaryViolationType PrimaryViolation_Confidence SecondaryViolation_Confidence "
        "NumberofPreviousPosts CountofFlaggedPosts is_possible_bot Captcha_tries"
    ),
    OF: (
        "order_id product_id quantity_requested customer_id order_total destination_zip package_weight "
        "shipping_speed order_priority"
    ),
}
OUTPUTS = {
    "get_business_profile": (
        "business_id business_name business_website business_address business_email business_type "
        "registration_number business_registration_state license_number tax_id"
    ),
    "verify_business_registration": "business_id registration_status license_expiry_date date_of_entry verified",
    "get_ownership_data": "business_id ubo_list ownership_layer_count offshore_jurisdiction_flag shell_company_suspected",
    "verify_ubo": "business_id ubo_verified ubo_list ownership_layer_count shell_company_suspected",
    "perform_sanctions_check": "business_id sanction_check_status pep_status offshore_jurisdiction_flag",
    "get_bank_data": "business_id bank_account_number banking_institution bank_account_type",
    "verify_bank_account": "business_id bank_verification_status verified",
    "calculate_risk_score": "business_id risk_score",
    "calculate_bot_probability": "userid bot_probability_index device_consistency_score",
    "calculate_user_trust_score": "userid user_trust_score",
    "calculate_content_severity": "content_id content_severity_index",
    "determine_content_disposition": "content_id final_score",
    "check_inventory": "product_id product_name inventory_status available_quantity quantity_requested can_fulfill",
    "validate_customer": "customer_id customer_status customer_tier approved fraud_score customer_name total_orders",
    "calculate_shipping": "shipping_cost delivery_days shipping_speed is_remote_area",
    "make_fulfillment_decision": "decision reason shipping_cost",
}


def _scalar(value):
    if type(value) not in (str, int, float, bool):
        raise ValueError("业务字段不得嵌入对象或列表")
    return value


def project_case(case: dict) -> dict:
    """编号只取业务域和原始实体 ID 的指纹。任何外部附加标签都不进入提示或工具。"""
    domain = case["domain"]
    row = {k: _scalar(case["row"][k]) for k in INPUTS[domain].split()}
    uid = row[KEYS[domain][0]]
    case_id = "sop_" + hashlib.sha256(f"{domain}:{uid}".encode()).hexdigest()[:12]
    return {"domain": domain, "upstream_id": uid, "case_id": case_id, "row": row}


def project_result(name: str, result: dict) -> dict:
    return {k: _scalar(result[k]) for k in OUTPUTS[name].split() if k in result}


def load_cases(path: str | Path, extra_csv_dir: str | Path | None = None) -> dict:
    """扩展组按原始行序抽第一条和原六题没有共享实体的记录，不按标签或工具结果选题。"""
    bundle = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = bundle["cases"]
    for case in cases:
        case.update(project_case(case))
        case["split"] = "original"
    if extra_csv_dir:
        for domain, keys in KEYS.items():
            raw = (Path(extra_csv_dir) / f"{domain}.csv").read_bytes()
            if hashlib.sha256(raw).hexdigest() != bundle["provenance"][domain]["csv_sha256"]:
                raise ValueError(f"{domain} CSV 与冻结指纹不符")
            existing = [c["row"] for c in cases if c["domain"] == domain]
            rows = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
            row = next(r for r in rows if all(r[k] != old[k] for old in existing for k in keys))
            cases.append({
                **project_case({"domain": domain, "row": row}),
                "split": "extra", "expected_decision": row[LABELS[domain]].strip().lower(),
            })
    if len({c["case_id"] for c in cases}) != len(cases):
        raise ValueError("案例编号重复")
    return bundle
