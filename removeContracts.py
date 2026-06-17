import json
import boto3
from datetime import datetime, date

s3 = boto3.client("s3")

BUCKET = "salesforce-sqills-contract-tariff-sync"

SF_PREFIX = "raw-sf-extract/"
SQILLS_PREFIX = "sqills-contract-gets/"
OUTPUT_PREFIX = "upload-to-sqills/"


def get_today_file(prefix):

    today = date.today()

    response = s3.list_objects_v2(
        Bucket=BUCKET,
        Prefix=prefix
    )

    for obj in response.get("Contents", []):

        last_modified = obj["LastModified"].date()

        if last_modified == today:
            return obj["Key"]

    raise Exception(f"No file found for today in {prefix}")


def load_json_from_s3(key):
    obj = s3.get_object(Bucket=BUCKET, Key=key)
    return json.loads(obj["Body"].read())


def extract_corp_codes_to_remove(sf_data):

    today = date.today()
    corp_codes = set()

    for record in sf_data.get("records", []):

        end_date = record.get("B2b_RouteEndDate__c")
        expired = False

        if end_date:
            end_date = datetime.strptime(end_date, "%Y-%m-%d").date()
            expired = end_date <= today

        children = record.get("NR_to_Account_CTCs__r", {}).get("records", [])

        for c in children:

            acct = c.get("Account_CTC__r", {})
            corp = acct.get("Corp_Tracking_Type_and_Code__r", {})

            corp_code = corp.get("Corp_Code__c")
            active = acct.get("Active__c")

            if not corp_code:
                continue

            # remove if route expired OR inactive
            if expired or active is False:
                corp_codes.add(corp_code)

    return corp_codes


def remove_contracts(sqills_data, corp_codes):

    for patch in sqills_data.get("patchRequests", []):

        contracts = patch.get("body", {}).get("contracts", [])

        filtered = [c for c in contracts if c not in corp_codes]

        patch["body"]["contracts"] = filtered

    return sqills_data

def lambda_handler(event, context):

    # Find today's files
    sf_file = get_today_file(SF_PREFIX)
    sqills_file = get_today_file(SQILLS_PREFIX)

    print("Salesforce file:", sf_file)
    print("Sqills file:", sqills_file)

    # Load JSON
    sf_data = load_json_from_s3(sf_file)
    sqills_data = load_json_from_s3(sqills_file)

    # Extract corp codes to remove
    corp_codes = extract_corp_codes_to_remove(sf_data)

    if corp_codes:
        print("Removing corp codes:", corp_codes)
        updated = remove_contracts(sqills_data, corp_codes)
    else:
        print("No contracts need removal")
        updated = sqills_data  # keep original data unchanged

    # Write result to new S3 location
    output_key = OUTPUT_PREFIX + f"sqills_patch_{date.today().isoformat()}.json"

    s3.put_object(
        Bucket=BUCKET,
        Key=output_key,
        Body=json.dumps(updated, indent=2)
    )

    print("Updated file written to:", output_key)

    return {
        "status": "success",
        "removed_contracts": list(corp_codes),
        "output_file": output_key
    }