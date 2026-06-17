import json
import os
import boto3
import urllib.request
import urllib.error

s3 = boto3.client("s3")

API_HOST = os.environ.get("BASE_API_URL")  
TOKEN_URL = os.environ.get("TOKEN_URL") 
USER_NAME = os.environ.get("API_USERNAME")
PASSWORD = os.environ.get("API_PASSWORD")
BASIC_AUTH = os.environ.get("BASIC_AUTH")

def get_access_token():
    token_body = {
        "grant_type": "https://com.sqills.s3.oauth.agent",
        "username": USER_NAME,
        "password": PASSWORD
    }

    json_data = json.dumps(token_body).encode("utf-8")

    req = urllib.request.Request(
        TOKEN_URL,
        data=json_data,  
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Basic {BASIC_AUTH}"
        }
    )

    try:
        with urllib.request.urlopen(req) as response:
            body = response.read().decode("utf-8")
            print("TOKEN RESPONSE:", body)
            token_json = json.loads(body)
            return token_json.get("access_token")

    except urllib.error.HTTPError as e:
        error_body = e.read().decode()
        raise Exception(f"{e.code} - {error_body}")

def lambda_handler(event, context):
    """
    Expected event structure:
    {
        "bucket": "source-bucket-name",
        "key": "path/to/file.json"
    }
    """

    import datetime

    bucket = os.environ.get("SOURCE_BUCKET")
    source_prefix = os.environ.get("SOURCE_PREFIX")
    destination_prefix = os.environ.get("DESTINATION_PREFIX")
    

    if not bucket:
        raise Exception("SOURCE_BUCKET environment variable not set")

    # Get today's date (UTC)
    today = datetime.datetime.utcnow().date()

    # List objects in bucket
    response = s3.list_objects_v2(
        Bucket=bucket,
        Prefix=source_prefix
    )

    if "Contents" not in response:
        raise Exception("No files found in bucket")

    # Filter JSON files created today
    today_files = [
        obj for obj in response["Contents"]
        if obj["Key"].endswith(".json")
        and obj["LastModified"].date() == today
    ]

    if not today_files:
        raise Exception("No JSON files found for today")

    # Optional: pick most recently modified today
    latest_file = max(today_files, key=lambda x: x["LastModified"])

    key = latest_file["Key"]

    print(f"Using file: {key}")
    
    # --- Get authentication token ---
    token = get_access_token()

    # 1️⃣ Read file from S3
    response = s3.get_object(Bucket=bucket, Key=key)
    file_content = response["Body"].read().decode("utf-8")
    data = json.loads(file_content)

    # 2️⃣ Iterate through patchRequests
    for patch in data.get("patchRequests", []):
        tariff_code = patch.get("tariffCode")

        if not tariff_code:
            continue

        # 3️⃣ Call API
        url = f"{API_HOST}/api/v3/fare/tariffs/{tariff_code}/contracts"

        req = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Content-Type": "application/json",
                # Add Authorization header 
                "Authorization": f"Bearer {token}"
            }
        )

        try:
            with urllib.request.urlopen(req) as api_response:
                api_body = api_response.read().decode("utf-8")
                api_data = json.loads(api_body)

                contracts = api_data.get("contracts", [])

                # 4️⃣ Update JSON structure
                existing_contracts = patch["body"].get("contracts", [])

                # Merge + remove duplicates while preserving order
                combined = list(dict.fromkeys(existing_contracts + contracts))

                patch["body"]["contracts"] = combined

        except Exception as e:
            print(f"Error fetching contracts for {tariff_code}: {str(e)}")
            raise

    # 5️⃣ Save updated JSON back to S3
    updated_json = json.dumps(data, indent=2)

    filename = os.path.basename(key)
    new_key = f"{destination_prefix}{filename}"

    s3.put_object(
        Bucket=bucket,
        Key=new_key,
        Body=updated_json.encode("utf-8"),
        ContentType="application/json"
    )

    print(f"Updated file saved to: {new_key}")

    return {
        "statusCode": 200,
        "message": "Contracts successfully updated",
        "processedTariffs": len(data.get("patchRequests", []))
    }