import json
import requests
import os
import time
from datetime import datetime
import boto3

def lambda_handler(event, context):
    try:
        SF_CLIENT_ID = os.environ["SF_CLIENT_ID"]
        SF_USERNAME = os.environ["SF_USERNAME"]
        SF_LOGIN_URL = os.environ["SF_LOGIN_URL"]
        SF_PASSWORD = os.environ["SF_PASSWORD"]
        SF_CLIENT_SECRET = os.environ["SF_CLIENT_SECRET"]
        RAW_BUCKET = os.environ["RAW_SF_BUCKET"]

        soql = (
            "SELECT Id, Name, B2b_Route__c, B2b_RouteEndDate__c, S3_BeNe_EStandard_Tariff_Codes__c, "
            "S3_BeNe_EPlus_Tariff_Codes__c, S3_BeNe_EPremier_Tariff_Codes__c, "
            "(SELECT Account_CTC__r.Corp_Tracking_Type_and_Code__r.Corp_Code__c, "
            "Account_CTC__r.Corp_Tracking_Type_and_Code__r.RecordType.Name, "
            "Account_CTC__r.Corp_Tracking_Type_and_Code__r.Active__c "
            "FROM NR_to_Account_CTCs__r "
            "WHERE Account_CTC__r.Corp_Tracking_Type_and_Code__r.Corp_Type__c = 'SNCF_FCECode') "            
            "FROM B2b_NrDetails__c "
            "WHERE  Sent_to_S3_Status__c = 'To be Extracted' "
        )

        # Authenticate
        token_url = f"{SF_LOGIN_URL}/services/oauth2/token"
        data = {
            "grant_type": "password",
            "client_id": SF_CLIENT_ID,
            "client_secret": SF_CLIENT_SECRET,
            "username": SF_USERNAME,
            "password": SF_PASSWORD
        }

        auth_response = requests.post(token_url, data=data)
        auth_response.raise_for_status()

        auth_json = auth_response.json()
        access_token = auth_json["access_token"]
        instance_url = auth_json["instance_url"]

        # Query Salesforce
        query_url = f"{instance_url}/services/data/v58.0/query"
        response = requests.get(
            query_url,
            headers={"Authorization": f"Bearer {access_token}"},
            params={"q": soql}
        )
        response.raise_for_status()

        sf_data = response.json()

        # Store Salesforce response in S3
        s3_client = boto3.client("s3")

        timestamp = int(time.time())
        s3_key = f"raw-sf-extract/{timestamp}.json"

        s3_client.put_object(
            Bucket=RAW_BUCKET,
            Key=s3_key,
            Body=json.dumps(sf_data, indent=2),
            ContentType="application/json"
        )

        print(f"Successfully uploaded to {RAW_BUCKET}/{s3_key}")

        return {
            "statusCode": 200,
            "body": json.dumps({"message": "Upload successful"})
        }

    except Exception as e:
        print(f"Error: {str(e)}")
        return {
            "statusCode": 500,
            "body": json.dumps({"error": str(e)})
        }