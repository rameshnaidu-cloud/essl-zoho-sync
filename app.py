import os
import time
import requests
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

# --- ZOHO CONFIGURATION (FETCHED FROM GITHUB SECRETS) ---
CLIENT_ID = os.environ.get("CLIENT_ID")
CLIENT_SECRET = os.environ.get("CLIENT_SECRET")
REFRESH_TOKEN = os.environ.get("ZOHO_REFRESH_TOKEN")

# Domains
ZOHO_ACCOUNTS_DOMAIN = "accounts.zoho.com"
ZOHO_API_DOMAIN = "people.zoho.com"

# --- ESSL CONFIGURATION ---
ESSL_URL = "http://esslcloud.com/alphatec/WebAPIService.asmx"
ESSL_USERNAME = "test_api"
ESSL_PASSWORD = "Test@1234"

DEVICES = [
    {"serial": "CGKK211560105", "dataset": "Alphatec_Bangalore"},
    {"serial": "CGKK211560090", "dataset": "Alphatec_Bhivandi"},
    {"serial": "CGKK211560102", "dataset": "Alphatec_Gurugam"},
    {"serial": "CGKK211560891", "dataset": "Alphatec_kolkata"},
    {"serial": "NFZ8243401524", "dataset": "Alphatec_Mumbai"}
]


def get_zoho_access_token():
    if not CLIENT_ID or not CLIENT_SECRET or not REFRESH_TOKEN:
        raise ValueError("Missing OAuth credentials in environment secrets!")

    token_url = f"https://{ZOHO_ACCOUNTS_DOMAIN}/oauth/v2/token"
    params = {
        "refresh_token": REFRESH_TOKEN,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "grant_type": "refresh_token"
    }
    response = requests.post(token_url, data=params, timeout=15)
    if response.status_code == 200:
        data = response.json()
        if "access_token" in data:
            return data["access_token"]
        else:
            raise Exception(f"Token error: {data}")
    raise Exception(f"Failed to refresh Zoho token: {response.text}")


def fetch_essl_logs_for_device(serial_number, dataset_name, from_date, to_date):
    soap_payload = f"""<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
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
        "SOAPAction": "http://tempuri.org/GetTransactionsLog"
    }

    try:
        response = requests.post(ESSL_URL, data=soap_payload, headers=headers, timeout=25)
        if response.status_code == 200:
            root = ET.fromstring(response.content)
            namespaces = {
                'soap': 'http://schemas.xmlsoap.org/soap/envelope/',
                'temp': 'http://tempuri.org/'
            }
            strlist_node = root.find('.//temp:strDataList', namespaces)
            if strlist_node is not None and strlist_node.text:
                return strlist_node.text
    except Exception as e:
        print(f"Error connecting to eSSL for {dataset_name}: {e}")
    return None


def run_sync_job():
    print("Direct sync task started via GitHub Actions...", flush=True)

    IST = timezone(timedelta(hours=5, minutes=30))
    today_ist = datetime.now(IST)
    from_date_str = today_ist.strftime("%Y/%m/%d 00:00:00")
    to_date_str = today_ist.strftime("%Y/%m/%d 23:59:59")

    all_records = []
    for dev in DEVICES:
        tsv_data = fetch_essl_logs_for_device(dev["serial"], dev["dataset"], from_date_str, to_date_str)
        if tsv_data:
            lines = tsv_data.strip().split('\n')
            count = 0
            # Extracts clean location name (e.g. "Alphatec_Bangalore" -> "Bangalore")
            clean_location = dev["dataset"].replace("Alphatec_", "").capitalize()

            for line in lines:
                parts = line.split('\t')
                if len(parts) >= 2:
                    emp_code = parts[0].strip()
                    log_time_str = parts[1].strip()
                    if emp_code and log_time_str:
                        all_records.append({
                            "empCode": emp_code,
                            "logTimeStr": log_time_str,
                            "location": clean_location
                        })
                        count += 1
            print(f"Parsed {count} records from {dev['dataset']}.")

    if not all_records:
        print("Sync completed: No punch records found for today.")
        return

    print(f"Total collected records: {len(all_records)}. Grouping by employee and date...")

    employee_punches = {}
    for record in all_records:
        emp_code = record["empCode"]
        raw_time = record["logTimeStr"].replace('/', '-')
        loc_name = record["location"]

        try:
            dt_obj = datetime.strptime(raw_time, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            dt_obj = datetime.strptime(raw_time, "%d-%m-%Y %H:%M:%S")

        log_date = dt_obj.strftime("%Y-%m-%d")
        key = (emp_code, log_date)

        if key not in employee_punches:
            employee_punches[key] = {"times": [], "location": loc_name}
        employee_punches[key]["times"].append(dt_obj)

    print("Authenticating with Zoho Accounts...")
    access_token = get_zoho_access_token()
    
    api_url = f"https://{ZOHO_API_DOMAIN}/people/api/attendance"
    headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}

    success_count = 0
    fail_count = 0

    for (emp_code, log_date), data in employee_punches.items():
        dt_list = data["times"]
        loc_name = data["location"]
        dt_list.sort()

        first_in = dt_list[0].strftime("%Y-%m-%d %H:%M:%S")

        payload = {
            "empId": str(emp_code),
            "sdate": log_date,
            "checkIn": first_in,
            "dateFormat": "yyyy-MM-dd HH:mm:ss",
            "location": loc_name
        }

        if len(dt_list) > 1 and dt_list[-1] > dt_list[0]:
            last_out = dt_list[-1].strftime("%Y-%m-%d %H:%M:%S")
            payload["checkOut"] = last_out
            print(f"Syncing [Emp: {emp_code} | Date: {log_date} | Loc: {loc_name}] -> In: {first_in} | Out: {last_out}")
        else:
            print(f"Syncing [Emp: {emp_code} | Date: {log_date} | Loc: {loc_name}] -> In: {first_in} | Out: None yet")

        success = False
        for attempt in range(3):
            try:
                response = requests.post(api_url, headers=headers, data=payload, timeout=20)
                resp_text = response.text.lower()

                if response.status_code == 200 and ("success" in resp_text or "duplicate" in resp_text or "updated" in resp_text):
                    success_count += 1
                    success = True
                    break
                else:
                    print(f"  -> Server response ({emp_code}): {response.status_code} - {response.text}")
                    break
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
                print(f"  -> Connection dropped for {emp_code}. Retrying attempt {attempt + 1}/3...")
                time.sleep(2)

        if not success:
            fail_count += 1

        time.sleep(0.5)

    print("\n--- Sync Complete ---")
    print(f"Successfully processed: {success_count} entries")
    print(f"Failed: {fail_count} entries")


if __name__ == "__main__":
    run_sync_job()
