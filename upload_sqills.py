import json
import boto3
import datetime
import urllib3
import os
from os import getenv

s3 = boto3.client("s3")
http = urllib3.PoolManager()

BUCKET_NAME = os.getenv("BUCKET_NAME")
BASE_API_URL = os.getenv("BASE_API_URL")
TOKEN_URL = os.getenv("TOKEN_URL")
PREFIX = os.getenv("SOURCE_BUCKET_PREFIX")
SF_PREFIX = os.getenv("SF_PREFIX")
SF_CLIENT_ID = os.environ["SF_CLIENT_ID"]
SF_USERNAME = os.environ["SF_USERNAME"]
SF_LOGIN_URL = os.environ["SF_LOGIN_URL"]
SF_PASSWORD = os.environ["SF_PASSWORD"]
SF_CLIENT_SECRET = os.environ["SF_CLIENT_SECRET"]
SF_URL = os.environ["SF_URL"]

# Mapping dictionary for Sqills org mapping
ORG_MAPPING = {
    "FCE New": [
        "Eurostar",
        "PAO_AGENT_AGENT",
        "PAO_AGENT_DIGITAL",
        "PAO_SBT_DIGITAL",
        "EIL_DIGITAL",
        "EIL_DIGITAL_FR",
        "EIL_DIGITAL_BE"
    ],
    "GND BE": [
        "Eurostar",
        "PAO_BENE_AGENT",
        "PAO_BENE_DIGITAL",
        "EIL_DIGITAL",
        "EIL_DIGITAL_BE",
        "SNCB_HELPDESK_AGENT_PORTAL",
        "SNCB_RSC_AGENT_PORTAL"
    ],
    "GND NL": [
        "Eurostar",
        "PAO_BENE_AGENT",
        "PAO_BENE_DIGITAL",
        "EIL_DIGITAL",
        "EIL_DIGITAL_NL",
        "EIL_DIGITAL_BE"
    ]
}

DESTINATION_TO_RECORDTYPE = {
    "France": "FCE New",
    "Belgium": "GND BE",
    "The Netherlands": "GND NL"
}

#Get latest file from S3 bucket
def get_latest_file(prefix):
    response = s3.list_objects_v2(
        Bucket=BUCKET_NAME,
        Prefix=SF_PREFIX
    )

    if "Contents" not in response:
        raise Exception(f"No files found in {prefix}")

    # ignore folder placeholders
    files = [obj for obj in response["Contents"] if not obj["Key"].endswith("/")]

    if not files:
        raise Exception(f"No valid files found in {prefix}")

    latest = sorted(files, key=lambda x: x["LastModified"], reverse=True)[0]

    print(f"Using file: {latest['Key']}")
    return latest["Key"]

# Extract list of missing contracts from Sqills error response
def extract_missing_contracts(response_body):
    data = json.loads(response_body)
    errors = data.get("errors", [])
    
    missing = []
   
    for err in errors:
        if err.get("code") == "contract_code_not_exist":
            got = err.get("context", {}).get("got", "")
            missing = [c.strip() for c in got.split(",")]
    
    return missing

# Extract contract types from SF data
def extract_contract_types(sf_content):
    
    contract_types = {}

    for record in sf_content.get("records", []):

        route = record.get("B2b_Route__c")   # <-- define route here
        print(f"Processing route: {route}")

        relations = record.get("NR_to_Account_CTCs__r", {}).get("records", [])

        for rel in relations:
            ctc = rel.get("Account_CTC__r", {}).get("Corp_Tracking_Type_And_Code__r", {})
            code = ctc.get("Corp_Code__c")
            record_type = ctc.get("RecordType", {}).get("Name")

            if code and record_type:
                contract_types[code] = {
                    "record_type": record_type,
                    "route": route    
                }

        print(f"Adding contract {code} -> {record_type}, route={route}")

    return contract_types

# Extract Salesforce IDs from SF data
def extract_salesforce_ids(sf_content):

    ids = []

    for record in sf_content.get("records", []):
        record_id = record.get("Id")

        if record_id:
            ids.append(record_id)

    return ids

# Build lookup dictionary of Contract Code -> Record Type
def build_contract_recordtype_lookup(sf_content):

    lookup = {}

    for record in sf_content.get("records", []):

        route = record.get("B2b_Route__c")

        relations = record.get("NR_to_Account_CTCs__r", {}).get("records", [])

        for rel in relations:
            ctc = rel.get("Account_CTC__r", {}).get("Corp_Tracking_Type_And_Code__r", {})
            code = ctc.get("Corp_Code__c")
            record_type = ctc.get("RecordType", {}).get("Name")

            if code:
                lookup[code] = {
                    "record_type": record_type,
                    "route": route
                }

    print("Contract type lookup:", lookup)

    return lookup

# Get OAuth token for Sqills API
def get_access_token():
    """Authenticate and retrieve OAuth access token."""
    
    token_body = {
        "grant_type": "https://com.sqills.s3.oauth.agent",
        "username": os.environ["S3_USERNAME"],
        "password": os.environ["S3_PASSWORD"]
    }

    response = http.request(
        "POST",
        TOKEN_URL,
        body=json.dumps(token_body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Accept": "application/json",
                 "Authorization": f"Basic {os.environ['S3_BASIC_AUTH']}"}
    )

    if response.status != 200:
        raise Exception(f"Token request failed: {response.status} {response.data.decode()}")

    token_json = json.loads(response.data.decode())
    return token_json.get("access_token")

# Get Salesforce Authentication token
def get_sf_token():
    token_url = f"{SF_LOGIN_URL}/services/oauth2/token"
    print("Requesting Salesforce token from:", token_url)
    
    body = {
        "grant_type": "password",
        "client_id": SF_CLIENT_ID,
        "client_secret": SF_CLIENT_SECRET,
        "username": SF_USERNAME,
        "password": SF_PASSWORD
    }

    print("Body:", body)

    response = http.request(
        "POST",
        token_url,
        fields=body
    )

    auth_json = json.loads(response.data.decode("utf-8"))

    print("Salesforce auth response:", auth_json)

    if "access_token" not in auth_json:
        raise Exception(f"Salesforce authentication failed: {auth_json}")

    sf_token = auth_json["access_token"]
    instance_url = auth_json["instance_url"]    

    return sf_token, instance_url

# Create new contracts in Sqills
def create_sqills_contracts(contracts, token):

    created = []

    for code in contracts:

        payload = {
            "code": code,
            "name": f"Contract {code}",
            "logo_url": "",
            "access_code": code,
            "additional_properties": {
                "source": "salesforce"
            }
        }

        url = f"{BASE_API_URL}/api/v3/management/contracts"

        print(f"Creating contract: {code}")

        response = http.request(
            "POST",
            url,
            body=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}"
            }
        )

        response_body = response.data.decode("utf-8")

        print("Create status:", response.status)
        print("Create response:", response_body)

        created.append({
            "contract": code,
            "status": response.status,
            "response": response_body
        })

    print("Created results:", created)

    return created    

# Get existing contracts from Sqill Orgs
def get_org_contracts(org, token):

    url = f"{BASE_API_URL}/api/v3/management/organizations/{org}"

    response = http.request(
        "GET",
        url,
        headers={
            "Authorization": f"Bearer {token}"
        }
    )

    data = json.loads(response.data.decode("utf-8"))

    contracts = data.get("included_contracts", [])

    return [c["code"] for c in contracts] 

# Add new contract to Sqills Org
def add_contract_to_org(org, contract_code, token):

    existing = get_org_contracts(org, token)

    if contract_code not in existing:
        existing.append(contract_code)

    payload = {
        "included_contracts": [{"code": c} for c in existing]
    }

    url = f"{BASE_API_URL}/api/v3/management/organizations/{org}"

    response = http.request(
        "PATCH",
        url,
        body=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}"
        }
    )

    print(f"Updated org {org} with contract {contract_code}")
    print("Status:", response.status)

# Assign contract to Sqills Org based on Contract Type
def assign_contract_to_orgs(contract_code, contract_types, token):

    record_type = contract_types.get(contract_code)

    if not record_type:
        print(f"No record type found for {contract_code}")
        return

    orgs = ORG_MAPPING.get(record_type, [])

    print(f"Assigning {contract_code} to organisations: {orgs}")

    for org in orgs:
        add_contract_to_org(org, contract_code, token)

# Update Salesforce Record with status and sync date
def update_salesforce_record(record_id, sf_token, sf_instance):

    today = datetime.datetime.utcnow().strftime("%Y-%m-%d")

    url = f"{SF_URL}services/data/v58.0/sobjects/B2b_NrDetails__c/{record_id}"

    body = {
        "Sent_to_S3__c": today,
        "Sent_to_S3_Status__c": "Integrated"
    }

    response = http.request(
        "PATCH",
        url,
        body=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {sf_token}"
        }
    )

    print(f"Salesforce update {record_id}: {response.status}")

# Trigger Sqills Orientation Data Update
def trigger_sqills_update(token):

    url = f"{BASE_API_URL}/api/v3/orientation-data/trigger-update"

    body = {
        "comment": "Salesforce Tariff Sync"
    }

    response = http.request(
        "POST",
        url,
        body=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}"
        }
    )

    print("Sqills orientation update:", response.status)

def resolve_record_type(contract_code, contract_lookup):

    info = contract_lookup.get(contract_code)
    print(f"Resolver input for {contract_code}: {info}")

    if not info:
        return None

    record_type = info.get("record_type")
    route = info.get("route")

    # If not an E4B type, use the normal mapping
    if "E4B" not in record_type and "Eurostar for Business" not in record_type:
        return record_type    

    if not route:
        print(f"E4B contract {contract_code} has no route")
        return None

    # Extract destination country (right side of route)
    destination = route.split("-")[-1].strip()

    mapped = DESTINATION_TO_RECORDTYPE.get(destination)

    print(f"E4B contract {contract_code} → destination {destination} → mapped to {mapped}")

    return mapped

############### MAIN FUNCTION #####################
def lambda_handler(event, context):

    today = datetime.datetime.utcnow().date()
    processed_contracts = set()

    # --- Find S3 file with today's LastModified ---
    response = s3.list_objects_v2(
        Bucket=BUCKET_NAME,
        Prefix=PREFIX
    )

    if "Contents" not in response:
        return {"status": "error", "message": "No files found in S3"}

    todays_key = None
    latest_time = None

    for obj in response.get("Contents", []):

        key = obj["Key"]

        # Ignore folder markers
        if key.endswith("/"):
            continue

        # Only process JSON files
        if not key.endswith(".json"):
            continue

        # Ensure file modified today
        if obj["LastModified"].date() != today:
            continue

        # Select latest file today
        if latest_time is None or obj["LastModified"] > latest_time:
            latest_time = obj["LastModified"]
            todays_key = key        

        print(f"Using file: {todays_key}")

    if not todays_key:
            raise Exception("No JSON file found for today")
    
    # --- Get SF Content ---
    sf_key = get_latest_file(SF_PREFIX)

    sf_obj = s3.get_object(
        Bucket=BUCKET_NAME,
        Key=sf_key
    )

    # Read Salesforce output and see what contracts we have and their record types (for later assignment to orgs) - and create new ones in Sqills if missing 
    # we want to avoid creating contracts if they already exist in Sqills, but we need to know their record type to assign them to the correct orgs
    sf_body = sf_obj["Body"].read()
    sf_content = json.loads(sf_body.decode("utf-8"))
    
    contract_types = extract_contract_types(sf_content)
    print(f"Contract lookup built with {len(contract_types)} entries")

    # show a sample of contracts
    for k, v in list(contract_types.items())[:5]:
        print(f"Sample contract lookup: {k} -> {v}")

    # Sqills token
    token = get_access_token()

    # Salesforce token
    sf_token, sf_instance = get_sf_token()

    # --- Read JSON content ---
    s3_file = s3.get_object(Bucket=BUCKET_NAME, Key=todays_key)
    raw_body = s3_file["Body"].read()
    print(f"Raw body length: {len(raw_body)}")
    content = json.loads(raw_body.decode("utf-8"))

    # --- Process each tariff in the JSON ---
    #contract_types = build_contract_recordtype_lookup(sf_content)

    # --- Extract Salesforce record IDs (for later update of status) ---
    salesforce_record_ids = extract_salesforce_ids(sf_content)
  
    patch_requests = content.get("patchRequests", [])

    print(f"Patch requests found: {len(patch_requests)}")    

    results = []

    # --- Add contractes if new  ---
    for req in patch_requests:

        tariff = req["tariffCode"]
        body = req["body"]

        url = f"{BASE_API_URL}/api/v3/fare/tariffs/{tariff}/contracts"

        response = http.request(
            "PATCH",
            url,
            body=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}"
            }
        )

        response_body = response.data.decode("utf-8")

        print("PATCH status:", response.status)
        print("PATCH response:", response_body)

        # --- Check if contracts missing ---
        if response.status == 422:

            missing_contracts = extract_missing_contracts(response_body)

            if missing_contracts:

                print(f"Missing contracts detected: {missing_contracts}")

                for contract in missing_contracts:

                    if contract in processed_contracts:
                        continue

                    print(f"Resolving contract {contract}")
                    print(f"Lookup entry: {contract_types.get(contract)}")

                    record_type = resolve_record_type(contract, contract_types)

                    if not record_type:
                        print(f"No record type found for {contract} — skipping creation")
                        processed_contracts.add(contract)
                        continue

                    try:

                        create_sqills_contracts([contract], token)

                        orgs = ORG_MAPPING.get(record_type, [])

                        print(f"{contract} belongs to {record_type}, assigning to {orgs}")

                        for org in orgs:
                            add_contract_to_org(org, contract, token)

                        processed_contracts.add(contract)

                    except Exception as e:
                        print(f"Error creating {contract}: {str(e)}")
                        processed_contracts.add(contract)
                        continue

                print("Retrying PATCH after attempting contract creation")

                response = http.request(
                    "PATCH",
                    url,
                    body=json.dumps(body).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {token}"
                    }
                )

                response_body = response.data.decode("utf-8")

                # If still failing, remove problematic contracts
                if response.status == 422:

                    still_missing = extract_missing_contracts(response_body)

                    print(f"Still failing contracts: {still_missing}")

                    if still_missing:

                        body["contracts"] = [
                            c for c in body["contracts"]
                            if c not in still_missing
                        ]

                        print("Retrying PATCH without failing contracts")

                        response = http.request(
                            "PATCH",
                            url,
                            body=json.dumps(body).encode("utf-8"),
                            headers={
                                "Content-Type": "application/json",
                                "Authorization": f"Bearer {token}"
                            }
                        )

                        response_body = response.data.decode("utf-8")

        results.append({
            "tariffCode": tariff,
            "status": response.status,
            "response": response_body
        })
    
    print("All tariffs processed")

    if not results:
        print("No tariffs to process")
        return

    # --- Final Status update in Salesforce ---
    success = all(r["status"] in [200, 204] for r in results)

    if success:
        print("All tariffs uploaded successfully")

        for record_id in salesforce_record_ids:
            update_salesforce_record(record_id, sf_token, sf_instance)

        trigger_sqills_update(token)

    else:
        print("Some tariffs failed, skipping Salesforce update")