import requests
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
import threading
import traceback
import time
from flask import Flask

app = Flask(__name__)

# --- ZOHO CONFIGURATION (USING YOUR PROVEN WORKING CREDENTIALS) ---
CLIENT_ID = "1000.I9W3EDUPDA5007L1YL1IYNBW6C2V9R"
CLIENT_SECRET = "3548eeeb85e04b655e65c3206aa408b5f95a3f821f"
REFRESH_TOKEN = "1000.9817343ee992d1ddc2439397708806ae.260601feb9b1ce166761cb4c1ee576e9"
ZOHO_DOMAIN = "people.zoho.com"
ZOHO_ACCOUNTS_DOMAIN = "accounts.zoho.com"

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
    """Generates a fresh Zoho access token using the permanent refresh token."""
    token_url = f"https://{ZOHO_ACCOUNTS_DOMAIN}/oauth/v2/token"
    params = {
        "refresh_token": REFRESH_TOKEN,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "grant_type": "refresh_token"
    }
    response = requests.post(token_url, data=params, timeout=15)
    if response.status_code == 200:
        return response.json().get("access_token")
    raise Exception(f"Failed to refresh Zoho token: {response.text}")

def fetch_essl_logs_for_device(serial_number, dataset_name, from_date, to_date):
    """Fetches raw TSV logs from strDataList for the specified device."""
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
            namespaces = {'soap': 'http://schemas.xmlsoap.org/soap/envelope/', 'temp': 'http://tempuri.org/'}
            strlist_node = root.find('.//temp:strDataList', namespaces)
            if strlist_node is not None and strlist_node.text:
                print(f"eSSL SUCCESS: Found logs for {dataset_name}", flush=True)
                return strlist_node.text
    except Exception as e:
        print(f"Error connecting to eSSL for {dataset_name}: {e}", flush=True)
    return None

def background_sync_task():
    try:
        print("Background sync task started...", flush=True)
        
        # Use IST Timezone for accurate daily windows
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
                for line in lines:
                    parts = line.split('\t')
                    if len(parts) >= 2:
                        emp_code = parts[0].strip()
                        log_time = parts[1].strip()
                        if emp_code and log_time:
                            all_records.append({"empCode": emp_code, "logTime": log_time})
                            count += 1
                print(f" -> Parsed {count} records from {dev['dataset']}.", flush=True)

        if not all_records:
            print("Sync completed: No punch records found for this time range.", flush=True)
            return

        print(f"Total collected records: {len(all_records)}. Grouping by employee and date...", flush=True)

        # Group punches by (Employee ID, Date)
        employee_punches = {}
        for record in all_records:
            emp_code = record["empCode"]
            log_time_str = record["logTime"]
            log_date = log_time_str.split(' ')[0]
            key = (emp_code, log_date)
            
            if key not in employee_punches:
                employee_punches[key] = []
            employee_punches[key].append(log_time_str)

        # Authenticate and push using reference POST data payload structure
        print("Authenticating with Zoho...", flush=True)
        access_token = get_zoho_access_token()
        api_url = f"https://{ZOHO_DOMAIN}/people/api/attendance"
        headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}

        success_count = 0
        fail_count = 0

        for (emp_code, log_date), punches in employee_punches.items():
            punches.sort()
            check_in = punches[0]
            check_out = punches[-1] if len(punches) > 1 else punches[0]

            payload = {
                "empId": emp_code,
                "checkIn": check_in,
                "checkOut": check_out,
                "dateFormat": "yyyy-MM-dd HH:mm:ss"
            }

            success = False
            for attempt in range(3):
                try:
                    response = requests.post(api_url, headers=headers, data=payload, timeout=20)
                    if response.status_code == 200 and "success" in response.text.lower():
                        success_count += 1
                        success = True
                        break
                    else:
                        print(f"  -> Zoho error for emp {emp_code}: {response.status_code} - {response.text}", flush=True)
                        break
                except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
                    print(f"  -> Connection dropped for emp {emp_code}. Retrying attempt {attempt + 1}/3...", flush=True)
                    time.sleep(2)
            
            if not success:
                fail_count += 1
            time.sleep(0.2)

        print(f"Background sync finished. Successfully synced: {success_count}, Failed/Skipped: {fail_count}.", flush=True)

    except Exception as e:
        print("CRITICAL ERROR IN BACKGROUND TASK:", flush=True)
        traceback.print_exc()

@app.route("/sync", methods=["GET", "POST"])
def run_sync():
    sync_thread = threading.Thread(target=background_sync_task)
    sync_thread.start()
    return "Sync triggered successfully in the background.", 200

@app.route("/")
def home():
    return "eSSL to Zoho Sync Server is live!", 200

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=10000)
