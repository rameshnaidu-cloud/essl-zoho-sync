import requests
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
import threading
import traceback
from flask import Flask

app = Flask(__name__)

# --- ZOHO CREDENTIALS (US .COM HOSTED) ---
CLIENT_ID = "1000.XBUL3D58B82IVHZYJMVLXNTHAKC51Y"
CLIENT_SECRET = "f68b09a43508c2a4ecae0d7f5f399d52646a36c402"
REFRESH_TOKEN = "1000.a8f8726ac5bf47452a433e5cc8db0240.9caf94b2961c96c6feaa7baae21aad39"  # Keep your working refresh token here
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

def format_zoho_date(date_str):
    try:
        dt = datetime.strptime(date_str.strip(), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        try:
            dt = datetime.strptime(date_str.strip(), "%Y/%m/%d %H:%M:%S")
        except ValueError:
            return date_str
    return dt.strftime("%d-%b-%Y %H:%M:%S")

def get_zoho_access_token():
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
    raise Exception(f"Token refresh error: {response.text}")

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
    headers = {"Host": "esslcloud.com", "Content-Type": "text/xml; charset=utf-8", "SOAPAction": "http://tempuri.org/GetTransactionsLog"}
    try:
        response = requests.post(ESSL_URL, data=soap_payload, headers=headers, timeout=25)
        print(f"eSSL Status for {dataset_name}: {response.status_code}", flush=True)
        if response.status_code == 200:
            root = ET.fromstring(response.content)
            namespaces = {'soap': 'http://schemas.xmlsoap.org/soap/envelope/', 'temp': 'http://tempuri.org/'}
            strlist_node = root.find('.//temp:strDataList', namespaces)
            if strlist_node is not None and strlist_node.text:
                print(f"eSSL SUCCESS: Found logs for {dataset_name}", flush=True)
                return strlist_node.text
            else:
                print(f"eSSL NOTICE: Empty data returned for {dataset_name}", flush=True)
        else:
            print(f"eSSL ERROR for {dataset_name}: {response.text}", flush=True)
    except Exception as e:
        print(f"Error connecting to eSSL for {dataset_name}: {e}", flush=True)
    return None

def background_sync_task():
    try:
        print("Background sync task started...", flush=True)
        
        # Force IST Timezone (UTC + 5:30) so Render queries the correct Indian calendar day
        IST = timezone(timedelta(hours=5, minutes=30))
        today_ist = datetime.now(IST)
        from_date_str = today_ist.strftime("%Y/%m/%d 00:00:00")
        to_date_str = today_ist.strftime("%Y/%m/%d 23:59:59")
        print(f"Querying eSSL for date range: {from_date_str} to {to_date_str} IST", flush=True)
        
        all_records = []
        for dev in DEVICES:
            tsv_data = fetch_essl_logs_for_device(dev["serial"], dev["dataset"], from_date_str, to_date_str)
            if tsv_data:
                lines = tsv_data.strip().split('\n')
                for line in lines:
                    parts = line.split('\t')
                    if len(parts) >= 2:
                        emp_code, log_time = parts[0].strip(), parts[1].strip()
                        if emp_code and log_time:
                            all_records.append({"empCode": emp_code, "logTime": log_time})

        if not all_records:
            print("Sync completed: No punch records found for this time range across any device.", flush=True)
            return

        employee_punches = {}
        for record in all_records:
            key = (record["empCode"], record["logTime"].split(' ')[0])
            employee_punches.setdefault(key, []).append(record["logTime"])

        print("Authenticating with Zoho...", flush=True)
        access_token = get_zoho_access_token()
        headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}
        success_count = 0
        duplicate_count = 0

        for (emp_code, log_date), punches in employee_punches.items():
            punches.sort()
            params = {
                "dateFormat": "dd-MMM-yyyy HH:mm:ss",
                "checkIn": format_zoho_date(punches[0]),
                "checkOut": format_zoho_date(punches[-1] if len(punches) > 1 else punches[0]),
                "empId": emp_code
            }
            try:
                resp = requests.post(f"https://{ZOHO_DOMAIN}/people/api/attendance", headers=headers, params=params, timeout=15)
                if resp.status_code == 200:
                    if "success" in resp.text.lower():
                        success_count += 1
                    elif "duplicate" in resp.text.lower():
                        duplicate_count += 1
                    else:
                        print(f"Zoho rejected emp {emp_code}: {resp.text}", flush=True)
                else:
                    print(f"Zoho HTTP error for emp {emp_code}: {resp.status_code} - {resp.text}", flush=True)
            except Exception as err:
                print(f"Error pushing record for emp {emp_code}: {err}", flush=True)

        print(f"Background sync finished. New pushed: {success_count}, Already synced (Duplicates): {duplicate_count}.", flush=True)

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
