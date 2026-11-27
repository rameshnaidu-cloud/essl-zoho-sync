import os
import json
import requests
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

# --- ZOHO CONFIGURATION (FETCHED FROM GITHUB SECRETS / ENV) ---
CLIENT_ID = os.environ.get("CLIENT_ID")
CLIENT_SECRET = os.environ.get("CLIENT_SECRET")
REFRESH_TOKEN = os.environ.get("ZOHO_REFRESH_TOKEN")

# Set to .in or .com based on your Zoho account region
ZOHO_ACCOUNTS_DOMAIN = os.environ.get("ZOHO_ACCOUNTS_DOMAIN", "accounts.zoho.com")
ZOHO_API_DOMAIN = os.environ.get("ZOHO_API_DOMAIN", "people.zoho.com")

# Look back N days (0 = today only, 3 = last 3 days including today)
LOOKBACK_DAYS = int(os.environ.get("LOOKBACK_DAYS", "0"))

# --- ESSL CONFIGURATION ---

ESSL_URL = "http://esslcloud.com/alphatec/WebAPIService.asmx"
ESSL_USERNAME = "test_api"
ESSL_PASSWORD = "Test@1234"

DEVICES = [
    {"serial": "CGKK211560105", "dataset": "Alphatec_Bangalore", "location": "Bangalore"},
    {"serial": "CGKK211560090", "dataset": "Alphatec_Bhivandi", "location": "Bhivandi"},
    {"serial": "CGKK211560102", "dataset": "Alphatec_Gurugam", "location": "Gurugam"},
    {"serial": "CGKK211560891", "dataset": "Alphatec_kolkata", "location": "Kolkata"},
    {"serial": "NFZ8243401524", "dataset": "Alphatec_Mumbai", "location": "Mumbai"},
]

DATE_FORMATS = [
    "%Y-%m-%d %H:%M:%S",
    "%d-%m-%Y %H:%M:%S",
    "%Y/%m/%d %H:%M:%S",
    "%d/%m/%Y %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%d-%m-%Y %H:%M",
]


def parse_timestamp(raw_str: str):
    cleaned = " ".join(raw_str.strip().split())
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
    return None


def get_zoho_access_token() -> str:
    if not CLIENT_ID or not CLIENT_SECRET or not REFRESH_TOKEN:
        raise ValueError("Missing OAuth credentials (CLIENT_ID, CLIENT_SECRET, ZOHO_REFRESH_TOKEN).")

    token_url = f"https://{ZOHO_ACCOUNTS_DOMAIN}/oauth/v2/token"
    payload = {
        "refresh_token": REFRESH_TOKEN,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "grant_type": "refresh_token",
    }
    response = requests.post(token_url, data=payload, timeout=15)
    response.raise_for_status()
    data = response.json()

    if "access_token" not in data:
        raise RuntimeError(f"Zoho token response missing access_token: {data}")
    return data["access_token"]


def fetch_essl_logs_for_device(serial_number: str, dataset_name: str, from_date: str, to_date: str):
    soap_payload = f"""<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
               xmlns:xsd="http://www.w3.org/2001/XMLSchema"
               xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
  <soap:Body>
    <GetTransactionsLog xmlns="http://tempuri.org/">
      <FromDateTime>{from_date}</FromDateTime>
      <ToDateTime>{to_date}</ToDateTime>
      <SerialNumber>{serial_number}</SerialNumber>
      <UserName>{ESSL_USERNAME}</UserName>
      <UserPassword>{ESSL_PASSWORD}</UserPassword>
      <strDataList>{dataset_name}</strDataList>
    </GetTransactionsLog>
  </soap:Body>
</soap:Envelope>"""

    headers = {
        "Host": "esslcloud.com",
        "Content-Type": "text/xml; charset=utf-8",
        "SOAPAction": "http://tempuri.org/GetTransactionsLog",
    }

    try:
        response = requests.post(ESSL_URL, data=soap_payload.encode("utf-8"), headers=headers, timeout=25)
        if response.status_code != 200:
            print(f"[eSSL] HTTP {response.status_code} for {dataset_name} ({serial_number}): {response.text[:200]}")
            return None

        root = ET.fromstring(response.content)
        namespaces = {
            "soap": "http://schemas.xmlsoap.org/soap/envelope/",
            "temp": "http://tempuri.org/",
        }
        strlist_node = root.find(".//temp:strDataList", namespaces)
        if strlist_node is None:
            strlist_node = root.find(".//{http://tempuri.org/}strDataList")

        if strlist_node is not None and strlist_node.text:
            return strlist_node.text.strip()
        return ""
    except ET.ParseError as e:
        print(f"[eSSL] XML parse error for {dataset_name} ({serial_number}): {e}")
    except requests.RequestException as e:
        print(f"[eSSL] Network error for {dataset_name} ({serial_number}): {e}")
    return None


def run_sync_job():
    print("Starting eSSL -> Zoho People bulk sync...", flush=True)

    ist = timezone(timedelta(hours=5, minutes=30))
    now_ist = datetime.now(ist)
    start_dt = (now_ist - timedelta(days=max(0, LOOKBACK_DAYS))).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    end_dt = now_ist.replace(hour=23, minute=59, second=59, microsecond=0)

    from_date_str = start_dt.strftime("%Y/%m/%d %H:%M:%S")
    to_date_str = end_dt.strftime("%Y/%m/%d %H:%M:%S")
    print(f"Query window (IST): {from_date_str} to {to_date_str}")

    all_records = []
    for dev in DEVICES:
        tsv_data = fetch_essl_logs_for_device(
            dev["serial"], dev["dataset"], from_date_str, to_date_str
        )
        if not tsv_data:
            print(f"[eSSL] No data returned for {dev['dataset']} ({dev['serial']}).")
            continue

        location_name = dev.get("location") or dev["dataset"].replace("Alphatec_", "").title()
        count = 0

        for line in tsv_data.splitlines():
            if not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) < 2:
                continue

            emp_code = parts[0].strip()
            dt_obj = parse_timestamp(parts[1])
            if not emp_code or not dt_obj:
                print(f"[Skip] Unparseable line in {dev['dataset']}: {line!r}")
                continue

            all_records.append({
                "empCode": emp_code,
                "dt": dt_obj,
                "location": location_name,
            })
            count += 1

        print(f"[eSSL] Parsed {count} punches from {dev['dataset']} ({location_name}).")

    if not all_records:
        print("Sync finished: No valid punch records found.")
        return

    # Group punches by (empCode, date)
    employee_punches = {}
    for rec in all_records:
        log_date = rec["dt"].strftime("%Y-%m-%d")
        key = (rec["empCode"], log_date)
        if key not in employee_punches:
            employee_punches[key] = {
                "times": [],
                "location": rec["location"],
            }
        employee_punches[key]["times"].append(rec["dt"])

    bulk_data_list = []
    for (emp_code, _log_date), data in employee_punches.items():
        dt_list = sorted(set(data["times"]))
        entry = {
            "empId": emp_code,
            "checkIn": dt_list[0].strftime("%Y-%m-%d %H:%M:%S"),
            "location": data["location"],
        }
        if len(dt_list) > 1 and dt_list[-1] > dt_list[0]:
            entry["checkOut"] = dt_list[-1].strftime("%Y-%m-%d %H:%M:%S")
        bulk_data_list.append(entry)

    print(f"[Zoho] Prepared {len(bulk_data_list)} attendance records for bulkImport.")

    access_token = get_zoho_access_token()
    bulk_url = f"https://{ZOHO_API_DOMAIN}/people/api/attendance/bulkImport"
    headers = {
        "Authorization": f"Zoho-oauthtoken {access_token}",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    payload = {
        "data": json.dumps(bulk_data_list),
        "dateFormat": "yyyy-MM-dd HH:mm:ss",
    }

    response = requests.post(bulk_url, headers=headers, data=payload, timeout=30)
    print(f"[Zoho] HTTP {response.status_code}: {response.text}")
    response.raise_for_status()


if __name__ == "__main__":
    run_sync_job()
