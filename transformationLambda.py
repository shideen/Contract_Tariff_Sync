import json
import boto3
import time
from datetime import datetime
from collections import defaultdict

s3 = boto3.client("s3")

TARGET_BUCKET = "salesforce-sqills-contract-tariff-sync"
DESTINATION_PREFIX = 'transformed-data/'

# ---------- Helpers ----------

def extract_tariffs(record: dict) -> list[str]:
    """Extract and split all tariff codes from the record."""
    tariff_fields = [
        "S3_BeNe_EStandard_Tariff_Codes__c",
        "S3_BeNe_EPlus_Tariff_Codes__c",
        "S3_BeNe_EPremier_Tariff_Codes__c"
    ]

    tariffs = []

    for field in tariff_fields:
        value = record.get(field)
        if value:
            tariffs.extend(
                t.strip()
                for t in value.split(";")
                if t.strip()
            )

    return tariffs


def extract_contracts(record: dict) -> list[str]:
    """Extract contract codes, skipping records with null child relationships."""

    child_block = record.get("NR_to_Account_CTCs__r")

    # Filter out null child relationships immediately
    if not child_block:
        return []

    child_records = child_block.get("records", [])

    contracts = []

    for child in child_records:
        corp_code = (
            (child.get("Account_CTC__r") or {})
            .get("Corp_Tracking_Type_And_Code__r", {})
            .get("Corp_Code__c")
        )

        if corp_code:
            contracts.append(corp_code)

    return contracts


def build_tariff_contract_map(records: list[dict]) -> dict:
    """Build tariff -> contracts mapping, filtering invalid records."""

    tariff_map = defaultdict(set)

    for record in records:

        contracts = extract_contracts(record)

        # Skip records with no valid contracts
        if not contracts:
            continue

        tariffs = extract_tariffs(record)

        if not tariffs:
            continue

        for tariff in tariffs:
            for contract in contracts:
                tariff_map[tariff].add(contract)

    return tariff_map


# ---------- Lambda Handler ----------

def lambda_handler(event, context):

    try:
        # Support both S3 trigger and manual invocation
        if "Records" in event:
            source_bucket = event["Records"][0]["s3"]["bucket"]["name"]
            source_key = event["Records"][0]["s3"]["object"]["key"]

        elif "bucket" in event and "key" in event:
            source_bucket = event["bucket"]
            source_key = event["key"]

        else:
            raise Exception("Event must contain either S3 trigger Records or bucket/key")

        # Read source file
        response = s3.get_object(Bucket=source_bucket, Key=source_key)
        data = json.loads(response["Body"].read())

        records = data.get("records", [])

        print(f"Total records in file: {len(records)}")

        tariff_map = build_tariff_contract_map(records)

        print(f"Valid tariffs after filtering: {len(tariff_map)}")

        # Build final batch payload
        patch_requests = [
            {
                "tariffCode": tariff,
                "body": {
                    "contracts": sorted(list(contracts)),
                    "type": "INCLUDED"
                }
            }
            for tariff, contracts in tariff_map.items()
        ]

        final_output = {
            "patchRequests": patch_requests
        }

        # Do not create empty output file
        if not patch_requests:
            print("No valid tariff-contract mappings found. Skipping S3 write.")
            return {
                "statusCode": 200,
                "message": "No valid records to process."
            }

        timestamp = int(time.time())
        dt = datetime.utcfromtimestamp(timestamp)
        timestamp = dt.strftime("%Y%m%d_%H%M%S")

        output_key = f"{DESTINATION_PREFIX}sqills_patch_{timestamp}.json"

        s3.put_object(
            Bucket=TARGET_BUCKET,
            Key=output_key,
            Body=json.dumps(final_output, indent=2),
            ContentType="application/json"
        )

        print(f"Created {TARGET_BUCKET}/{output_key}")

        return {
            "statusCode": 200,
            "tariffs_processed": len(patch_requests)
        }

    except Exception as e:
        print(f"Error: {str(e)}")
        raise