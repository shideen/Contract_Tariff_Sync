# Contract-Tariff Sync

Automated pipeline that synchronises commercial tariff-contract mappings from **Salesforce** (B2B Negotiated Rate Details) into **Sqills S3** (inventory/booking system). The system runs daily via scheduled AWS Lambda functions, extracting negotiated rate data, transforming it, and pushing tariff-to-contract associations to Sqills.

---

## Table of Contents

1. [Architecture Overview](#architecture-overview)
2. [Pipeline Steps](#pipeline-steps)
3. [Files & Their Functions](#files--their-functions)
4. [How the Salesforce-to-Sqills Query Works](#how-the-salesforce-to-sqills-query-works)
5. [Postman Collection](#postman-collection)
6. [Sample CSV Files](#sample-csv-files)
7. [Execution Steps (Deployment)](#execution-steps-deployment)
8. [Environment Variables](#environment-variables)

---

## Architecture Overview

```
┌─────────────┐     ┌──────────────────┐     ┌─────────────────┐     ┌─────────────────┐
│  Salesforce  │────▶│  query_salesforce │────▶│ transformation  │────▶│  upload_sqills   │
│  (SF API)    │     │  (Lambda)        │     │  (Lambda)       │     │  (Lambda)        │
└─────────────┘     └───────┬──────────┘     └───────┬─────────┘     └────────┬────────┘
                            │ S3: raw-sf-extract/     │ S3: transformed-data/   │ Sqills S3 API
                            ▼                         ▼                         ▼
                      ┌──────────┐             ┌──────────────┐          ┌──────────────┐
                      │  Raw SF  │             │  Transformed  │          │   Sqills S3  │
                      │  JSON    │             │  PATCH JSON   │          │   Inventory  │
                      └──────────┘             └──────────────┘          └──────────────┘
```

The pipeline consists of three main Lambda functions orchestrated by S3 event triggers or scheduled CloudWatch Events:

1. **query_salesforce.py** – Queries Salesforce for NR records with `Sent_to_S3_Status__c = 'To be Extracted'` and stores the raw JSON in S3.
2. **transformationLambda.py** – Reads the raw JSON, transforms it into a `patchRequests` array (tariff code → list of contract codes), and writes the result to S3.
3. **upload_sqills.py** – Reads the transformed JSON, sends PATCH requests to Sqills to associate contracts with tariffs, auto-creates any missing contracts, assigns them to the correct Sqills organisations, updates Salesforce status, and triggers a Sqills orientation data refresh.

Additionally:
- **getSquillsContracts.py** – Fetches existing contracts already configured in Sqills and merges them with the Salesforce-derived contracts (to preserve existing associations).
- **removeContracts.py** – Removes expired or deactivated contract codes from the Sqills payload before uploading.

---

## Files & Their Functions

### 1. `query_salesforce.py`
**Purpose:** Fetches B2B Negotiated Rate Details (NR) records from Salesforce that are flagged as `'To be Extracted'`.

- **Authentication:** Salesforce OAuth 2.0 **Password Grant** flow (`grant_type=password`)
- **Query fields:**
  - `Id`, `Name`, `B2b_Route__c`, `B2b_RouteEndDate__c`
  - `S3_BeNe_EStandard_Tariff_Codes__c`, `S3_BeNe_EPlus_Tariff_Codes__c`, `S3_BeNe_EPremier_Tariff_Codes__c`
  - Child query: `NR_to_Account_CTCs__r` → `Corp_Tracking_Type_and_Code__r.Corp_Code__c`, `RecordType.Name`, `Active__c`
- **Filter:** `WHERE Sent_to_S3_Status__c = 'To be Extracted'`
- **Output:** Raw JSON stored to S3 under `raw-sf-extract/{timestamp}.json`

### 2. `transformationLambda.py`
**Purpose:** Transforms the raw Salesforce JSON into the Sqills-compatible PATCH payload format (tariff → contracts mapping).

- **Process:**
  1. Reads raw JSON from S3 (triggered by S3 PUT event on `raw-sf-extract/`)
  2. Extracts tariff codes (semicolon-separated) from three fields: `EStandard`, `EPlus`, `EPremier`
  3. Extracts contract codes (`Corp_Code__c`) from the child relationship
  4. Filters out records that have no valid contracts or no tariffs
  5. Builds a `map[tariffCode] → set[contractCode]`
  6. Outputs JSON structure:
     ```json
     {
       "patchRequests": [
         {
           "tariffCode": "TB00C00SBEDEEN",
           "body": {
             "contracts": ["C000332", "C00TFG8", "C000PV8"],
             "type": "INCLUDED"
           }
         }
       ]
     }
     ```
- **Output:** S3 `transformed-data/sqills_patch_{YYYYMMDD_HHMMSS}.json`

### 3. `upload_sqills.py`
**Purpose:** The main execution Lambda – reads transformed data and pushes it to Sqills.

**Capabilities:**
- **Sqills OAuth**: Obtains a Sqills API access token using the `https://com.sqills.s3.oauth.agent` grant type
- **Salesforce Re-auth**: Re-queries Salesforce to get contract record types and routes for org assignment
- **PATCH Tariff Contracts**: For each tariff code in the payload, sends `PATCH /api/v3/fare/tariffs/{tariffCode}/contracts`
- **Auto-create missing contracts**: If Sqills returns `422` with `contract_code_not_exist`, it:
  1. Creates the contract in Sqills (`POST /api/v3/management/contracts`)
  2. Determines the correct Sqills organisations based on the contract's RecordType and Route
  3. Assigns the contract to those organisations (`PATCH /api/v3/management/organizations/{org}`)
  4. Retries the original PATCH
  5. If still failing, removes problematic contracts and retries
- **Org Mapping Logic**: Maps Salesforce RecordTypes to Sqills organisations:
  - `"FCE New"` → `["Eurostar", "PAO_AGENT_AGENT", "PAO_AGENT_DIGITAL", "PAO_SBT_DIGITAL", "EIL_DIGITAL", "EIL_DIGITAL_FR", "EIL_DIGITAL_BE"]`
  - `"GND BE"` → `["Eurostar", "PAO_BENE_AGENT", "PAO_BENE_DIGITAL", "EIL_DIGITAL", "EIL_DIGITAL_BE", "SNCB_HELPDESK_AGENT_PORTAL", "SNCB_RSC_AGENT_PORTAL"]`
  - `"GND NL"` → `["Eurostar", "PAO_BENE_AGENT", "PAO_BENE_DIGITAL", "EIL_DIGITAL", "EIL_DIGITAL_NL", "EIL_DIGITAL_BE"]`
- **E4B Contract Routing**: For `E4B`/`Eurostar for Business` record types, the destination country is extracted from the route (e.g., `"France - Belgium"` → `"France"`) and mapped via `DESTINATION_TO_RECORDTYPE`:
  - `"France"` → `"FCE New"`
  - `"Belgium"` → `"GND BE"`
  - `"The Netherlands"` → `"GND NL"`
- **Salesforce Status Update**: On success, updates each Salesforce record: `Sent_to_S3__c` = today's date, `Sent_to_S3_Status__c` = `"Integrated"`
- **Sqills Orientation Refresh**: Calls `POST /api/v3/orientation-data/trigger-update` to propagate changes

### 4. `getSquillsContracts.py`
**Purpose:** Fetches existing contract codes already associated with each tariff in Sqills and merges them with the Salesforce-derived contracts, ensuring existing associations are preserved (not overwritten).

- Reads the transformed payload from S3
- For each tariff code, calls `GET /api/v3/fare/tariffs/{tariffCode}/contracts`
- Merges existing Sqills contracts with the Salesforce contracts (deduplicated, order-preserved)
- Saves the merged result to S3 under `sqills-contract-gets/`

### 5. `removeContracts.py`
**Purpose:** Removes expired or deactivated contracts from the Sqills upload payload before it's sent.

- Reads two inputs:
  - Salesforce raw data (`raw-sf-extract/`) – to identify expired/inactive contracts
  - Sqills merged data (`sqills-contract-gets/`) – the payload to be sanitised
- Logic: Removes a contract code if its associated route has ended (`B2b_RouteEndDate__c <= today`) OR if the child relationship has `Active__c = false`
- Outputs sanitised payload to `upload-to-sqills/`

### 6. `salesforce_api.yml`
**AWS CloudFormation / SAM Template** for deploying a standalone API Gateway + Lambda that queries Salesforce via **JWT Bearer Authentication** (hardcoded SOQL for a single NR record).

- **Resources created:**
  - `LambdaExecutionRole` – IAM role for Lambda
  - `SalesforceQueryLambda` – Python 3.12 Lambda with inline code
  - `ApiGatewayRestApi` – REST API at `/nr-details` (GET)
  - `LambdaInvokePermission` – Permission for API Gateway to invoke the Lambda
- **Lambda code:** Uses JWT (RS256) authentication to call Salesforce, executes a hardcoded SOQL for `NR-109506`
- **Auth flow:** JWT Bearer (Connected App private key) rather than Password Grant
- **Note:** This template deploys a simplified query API and is not the main pipeline — it's useful for ad-hoc manual testing

### 7. `salesforce query`
A plain-text file containing the full SOQL query used by the pipeline:
```sql
SELECT id, Name, B2b_Route__c, B2b_RouteEndDate__c,
       S3_BeNe_EStandard_Tariff_Codes__c,
       S3_BeNe_EPlus_Tariff_Codes__c,
       S3_BeNe_EPremier_Tariff_Codes__c,
       (SELECT Account_CTC__r.Corp_Tracking_Type_and_Code__r.Corp_Code__c,
               Account_CTC__r.Corp_Tracking_Type_and_Code__r.RecordType.Name,
               Account_CTC__r.Active__c
        FROM NR_to_Account_CTCs__r
        WHERE Account_CTC__r.Corp_Tracking_Type_and_Code__r.Corp_Type__c = 'SNCF_FCECode')
FROM B2b_NrDetails__c
WHERE Sent_to_S3_Status__c = 'To be Extracted'
  AND ((B2b_RouteStartDate__c <= TOMORROW AND B2b_RouteEndDate__c = null)
       OR B2b_RouteEndDate__c = TODAY)
```

### 8. `Contract-Tariff Sync.postman_collection.json`
Postman collection for manual testing of all API endpoints (see [Postman Collection](#postman-collection) section below).

### 9. Sample CSV Files
Files like `20251222 134417.csv`, `20251223 102127.csv`, etc. are manually-generated audit reports showing the tariff-contract assignments per account manager, used for business review (see [Sample CSV Files](#sample-csv-files) section).

---

## How the Salesforce-to-Sqills Query Works

### The Salesforce Object Model

```
B2b_NrDetails__c (Negotiated Rate Details)
│
├── Name                        (e.g., "NR-109506")
├── B2b_Route__c                (e.g., "France - Belgium")
├── B2b_RouteStartDate__c
├── B2b_RouteEndDate__c
├── Sent_to_S3_Status__c        (e.g., "To be Extracted", "Integrated")
├── Sent_to_S3__c               (date of sync)
│
├── S3_BeNe_EStandard_Tariff_Codes__c   (semicolon-delimited tariff codes)
├── S3_BeNe_EPlus_Tariff_Codes__c       (semicolon-delimited tariff codes)
├── S3_BeNe_EPremier_Tariff_Codes__c    (semicolon-delimited tariff codes)
│
└── NR_to_Account_CTCs__r (child relationship)
    └── Account_CTC__r
        └── Corp_Tracking_Type_and_Code__r
            ├── Corp_Code__c         (e.g., "C000332")
            ├── Corp_Type__c         (e.g., "SNCF_FCECode")
            └── RecordType.Name      (e.g., "FCE New", "GND BE", "GND NL", "E4B...")
```

### Query Logic

1. **Filtering:** The SOQL fetches only records where `Sent_to_S3_Status__c = 'To be Extracted'` — i.e., new or updated negotiated rates that have not yet been synchronised. An additional filter enforces that routes are either currently active (`start <= tomorrow AND no end date`) or ending today.

2. **Tariff Extraction:** Each NR record contains three tariff code fields (`EStandard`, `EPlus`, `EPremier`). Each field may contain multiple tariff codes separated by semicolons (`;`). The transformation Lambda splits them and maps each individual tariff code to the contract codes from the same record.

3. **Contract Extraction:** The child query `NR_to_Account_CTCs__r` connects each NR record to one or more corporate tracking codes (`Corp_Code__c`). These are the contract codes used in Sqills. Only records where `Corp_Type__c = 'SNCF_FCECode'` are included.

4. **Transformation to Sqills:** The resulting map is:
   ```
   tariffCode → [contractCode1, contractCode2, ...]
   ```
   This is serialised into an array of `patchRequests` objects, each containing a `tariffCode`, an array of `contracts`, and a `type` (always `"INCLUDED"`).

5. **Upload to Sqills:** The upload Lambda iterates over each tariff code and sends a `PATCH /api/v3/fare/tariffs/{tariffCode}/contracts` request with the contract list. If contracts don't exist in Sqills, they are auto-created and assigned to the appropriate organisations based on their RecordType and Route.

6. **Post-sync:** Successfully processed records have their Salesforce status updated to `"Integrated"`, and a Sqills orientation data update is triggered to propagate the changes.

### Visual Sequence

```
Salesforce                      Transformation               Sqills S3
    │                                │                          │
    │  ── SOQL (status=To Extract) ──▶                          │
    │  ◀── Raw JSON ────────────────                            │
    │                                │                          │
    │                    Tariff + Contract mapping               │
    │                                │                          │
    │                                │  ── PATCH tariff/contracts ──▶
    │                                │  ◀── 422 (missing) ─────────
    │                                │  ── POST create contract ──▶
    │                                │  ── PATCH org assignment ──▶
    │                                │  ── PATCH tariff (retry) ──▶
    │  ◀── PATCH status=Integrated   │  ◀── 200 ─────────────────
    │                                │  ── POST orientation update ──▶
```

---

## Postman Collection

File: **`Contract-Tariff Sync.postman_collection.json`**

This Postman collection provides ready-to-use API requests for manual testing of both Salesforce and Sqills endpoints.

### Importing
1. Open Postman
2. Click **Import** → **Upload Files** → Select `Contract-Tariff Sync.postman_collection.json`
3. The collection "Contract-Tariff Sync" will appear with the following requests:

### Collection Requests

| # | Request Name | Method | Endpoint | Description |
|---|-------------|--------|----------|-------------|
| 1 | **Salesforce - Get Access Token** | POST | `https://test.salesforce.com/services/oauth2/token` | Obtains a Salesforce OAuth token (Password Grant) |
| 2 | **Salesforce - Query Negotiated Rates Details** | GET | `/services/data/v58.0/query?q=...` | Executes the SOQL query for NR records |
| 3 | **Salesforce - Update Status** | PATCH | `/services/data/v58.0/sobjects/B2b_NrDetails__c/{id}` | Updates record status to "Integrated" (uses `{{today_yyyy_mm_dd}}` variable) |
| 4 | **Sqills - Get Access Token** | POST | `{{S3 Host}}/oauth/v2/token` | Obtains a Sqills API token |
| 5 | **Sqills - Get Contracts** | GET | `{{S3 Host}}/api/v3/management/contracts` | Lists all existing contracts in Sqills |
| 6 | **Sqills - Add Contract** | POST | `{{S3 Host}}/api/v3/management/contracts` | Creates a new contract in Sqills (sample: `TEST12345`) |
| 7 | **Sqills - Get Tariff Contracts** | GET | `{{S3 Host}}/api/v3/fare/tariffs/{tariffCode}/contracts` | Lists contracts associated with a specific tariff |
| 8 | **Sqills - Update Tariff Contracts** | PATCH | `{{S3 Host}}/api/v3/fare/tariffs/{tariffCode}/contracts` | Associates contracts with a tariff |
| 9 | **Sqills - Get Organizations** | GET | `{{S3 Host}}/api/v3/management/organizations/{org}` | Gets details of a Sqills organisation |
| 10 | **Sqills - Add Org Contracts** | PATCH | `{{S3 Host}}/api/v3/management/organizations/{org}` | Assigns contracts to a Sqills organisation |
| 11 | **Sqills - Update Orientation** | POST | `{{S3 Host}}/api/v3/orientation-data/trigger-update` | Triggers a Sqills orientation data refresh |

### Postman Variables

| Variable | Description | Sample Value |
|----------|-------------|-------------|
| `{{SF Token}}` | Salesforce access token (set from request #1 response) | `00D...` |
| `{{S3 Token}}` | Sqills access token (set from request #4 response) | `eyJ...` |
| `{{S3 Host}}` | Sqills API base URL | `https://api.eurostar-uat-acc.cloud.sqills.com` |
| `{{today_yyyy_mm_dd}}` | Current date in YYYY-MM-DD (auto-set by pre-request script in #3) | `2026-06-17` |

---

## Sample CSV Files

The CSV files in this repository (e.g., `20251222 134417.csv`, `20251223 102127.csv`, etc.) are **audit/review outputs** generated for business users to manually verify tariff-contract assignments before they are synced.

### CSV Column Headers

| Column | Description |
|--------|-------------|
| `Account Manager` | The Salesforce account manager responsible |
| `Account Name` | The B2B customer/account name |
| `Unique Code` | The corporate tracking code (contract code) |
| `Type of Unique Code` | The organisation type (`GND BE`, `GND NL`, `FCE New`) |
| `Road` | The route (e.g., `France - Belgium`, `London - The Netherlands`) |
| `Tariff Code Eurostar Standard` | EStandard tariff code (or blank if none) |
| `Percentage Discount Eurostar Standard` | Discount % for EStandard (or blank) |
| `Tariff Code Eurostar Plus` | EPlus tariff code (or blank) |
| `Percentage Discount Eurostar Plus` | Discount % for EPlus (or blank) |
| `Tariff Code Eurostar Premier` | EPremier tariff code (or blank) |
| `Percentage Discount Eurostar Premier` | Discount % for EPremier (or blank) |
| `Action Type` | `Add` (new assignment) or `Remove` (expired/deactivated) |

### Sample Row

```
AC, RADIO TELEVISION BELGE..., 40000165, GND BE,
France - Belgium, , , TH00C03SFRBEEN, 3%, , , Add
```

This means:
- Account Manager: AC (Antoine Cadrot)
- Account: Radio Television Belge...
- Contract Code: `40000165` (GND BE type)
- Route: France - Belgium
- Tariff `TH00C03SFRBEEN` (Eurostar Plus) has a 3% discount assigned as `Add`
- No EStandard or EPremier tariffs for this entry

These CSV files are **not** consumed by the pipeline itself — they are generated separately for business verification before the pipeline runs.

---

## Execution Steps (Deployment)

### Prerequisites
- AWS CLI configured with appropriate permissions
- Python 3.12+
- S3 bucket: `salesforce-sqills-contract-tariff-sync`
- Salesforce Connected App with Password Grant flow enabled
- Sqills API credentials (client ID/secret for basic auth, username/password for OAuth agent grant)

### 1. Deploy Salesforce Query Lambda

```bash
# Package query_salesforce.py as a Lambda zip
zip -r query_salesforce.zip query_salesforce.py

# Create Lambda function
aws lambda create-function \
  --function-name SalesforceQueryLambda \
  --runtime python3.12 \
  --handler query_salesforce.lambda_handler \
  --role arn:aws:iam::<ACCOUNT>:role/<LAMBDA_EXECUTION_ROLE> \
  --zip-file fileb://query_salesforce.zip \
  --environment Variables={
    SF_CLIENT_ID=<value>,
    SF_USERNAME=<value>,
    SF_LOGIN_URL=https://test.salesforce.com,
    SF_PASSWORD=<value>,
    SF_CLIENT_SECRET=<value>,
    RAW_SF_BUCKET=salesforce-sqills-contract-tariff-sync
  } \
  --timeout 60
```

### 2. Schedule the Query Lambda

Create a CloudWatch Events rule to trigger daily:

```bash
aws events put-rule \
  --name DailySalesforceQuery \
  --schedule-expression "cron(0 6 * * ? *)" \
  --state ENABLED

aws events put-targets \
  --rule DailySalesforceQuery \
  --targets "Id"="1","Arn"="arn:aws:lambda:<region>:<account>:function:SalesforceQueryLambda"
```

### 3. Deploy Transformation Lambda

Create with S3 trigger on the `raw-sf-extract/` prefix:

```bash
zip -r transformation.zip transformationLambda.py

aws lambda create-function \
  --function-name SalesforceSqillsTransformer \
  --runtime python3.12 \
  --handler transformationLambda.lambda_handler \
  --role arn:aws:iam::<ACCOUNT>:role/<LAMBDA_EXECUTION_ROLE> \
  --zip-file fileb://transformation.zip \
  --timeout 120
```

Add S3 event notification on the source bucket for `raw-sf-extract/` → triggers the Transformer Lambda.

### 4. Optionally Deploy getSquillsContracts Lambda

If you want to preserve existing Sqills tariff-contract associations:

```bash
zip -r getSquillsContracts.zip getSquillsContracts.py

aws lambda create-function \
  --function-name GetSquillsContracts \
  --runtime python3.12 \
  --handler getSquillsContracts.lambda_handler \
  --role arn:aws:iam::<ACCOUNT>:role/<LAMBDA_EXECUTION_ROLE> \
  --zip-file fileb://getSquillsContracts.zip \
  --environment Variables={
    BASE_API_URL=<Sqills API URL>,
    TOKEN_URL=<Sqills OAuth token URL>,
    API_USERNAME=<value>,
    API_PASSWORD=<value>,
    BASIC_AUTH=<base64(client_id:client_secret)>,
    SOURCE_BUCKET=salesforce-sqills-contract-tariff-sync,
    SOURCE_PREFIX=transformed-data/,
    DESTINATION_PREFIX=sqills-contract-gets/
  }
```

### 5. Optionally Deploy removeContracts Lambda

To automatically remove expired/deactivated contracts:

```bash
zip -r removeContracts.zip removeContracts.py

aws lambda create-function \
  --function-name RemoveExpiredContracts \
  --runtime python3.12 \
  --handler removeContracts.lambda_handler \
  --role arn:aws:iam::<ACCOUNT>:role/<LAMBDA_EXECUTION_ROLE> \
  --zip-file fileb://removeContracts.zip
```

### 6. Deploy Upload to Sqills Lambda

```bash
zip -r upload_sqills.zip upload_sqills.py

aws lambda create-function \
  --function-name UploadToSqills \
  --runtime python3.12 \
  --handler upload_sqills.lambda_handler \
  --role arn:aws:iam::<ACCOUNT>:role/<LAMBDA_EXECUTION_ROLE> \
  --zip-file fileb://upload_sqills.zip \
  --environment Variables={
    BUCKET_NAME=salesforce-sqills-contract-tariff-sync,
    BASE_API_URL=<Sqills API URL>,
    TOKEN_URL=<Sqills OAuth token URL>,
    SOURCE_BUCKET_PREFIX=transformed-data/,
    SF_PREFIX=raw-sf-extract/,
    SF_CLIENT_ID=<value>,
    SF_USERNAME=<value>,
    SF_LOGIN_URL=https://test.salesforce.com,
    SF_PASSWORD=<value>,
    SF_CLIENT_SECRET=<value>,
    SF_URL=https://eurostar--uat.sandbox.my.salesforce.com
  } \
  --timeout 300
```

### 7. (Optional) Deploy the CloudFormation template

For the standalone API Gateway + JWT-based Salesforce query:

```bash
aws cloudformation deploy \
  --template-file salesforce_api.yml \
  --stack-name salesforce-query-api \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides \
    SalesforceLoginUrl=https://test.salesforce.com \
    SalesforceClientId=<value> \
    SalesforceUsername=<value> \
    SalesforcePrivateKey="$(cat private-key.pem)"
```

### 8. Test the Pipeline End-to-End

```bash
# Manually invoke the query lambda
aws lambda invoke \
  --function-name SalesforceQueryLambda \
  --payload '{}' \
  response.json

# Check raw data was written to S3
aws s3 ls s3://salesforce-sqills-contract-tariff-sync/raw-sf-extract/

# Check transformed data
aws s3 ls s3://salesforce-sqills-contract-tariff-sync/transformed-data/

# Monitor CloudWatch Logs
aws logs describe-log-groups --log-group-name-prefix /aws/lambda/UploadToSqills
```

---

## Environment Variables

### query_salesforce.py
| Variable | Description |
|----------|-------------|
| `SF_CLIENT_ID` | Salesforce Connected App Client ID |
| `SF_USERNAME` | Salesforce username |
| `SF_LOGIN_URL` | Salesforce login endpoint (`https://test.salesforce.com` or `https://login.salesforce.com`) |
| `SF_PASSWORD` | Salesforce password (appended with security token if required) |
| `SF_CLIENT_SECRET` | Salesforce Connected App Client Secret |
| `RAW_SF_BUCKET` | S3 bucket name for raw Salesforce JSON |

### upload_sqills.py
| Variable | Description |
|----------|-------------|
| `BUCKET_NAME` | S3 bucket name |
| `BASE_API_URL` | Sqills API base URL (e.g., `https://api.eurostar-uat-acc.cloud.sqills.com`) |
| `TOKEN_URL` | Sqills OAuth token endpoint (e.g., `https://api.eurostar-uat-acc.cloud.sqills.com/oauth/v2/token`) |
| `SOURCE_BUCKET_PREFIX` | Prefix for transformed data (e.g., `transformed-data/`) |
| `SF_PREFIX` | Prefix for raw Salesforce data (e.g., `raw-sf-extract/`) |
| `SF_CLIENT_ID` | Salesforce Connected App Client ID |
| `SF_USERNAME` | Salesforce username |
| `SF_LOGIN_URL` | Salesforce login endpoint |
| `SF_PASSWORD` | Salesforce password |
| `SF_CLIENT_SECRET` | Salesforce Connected App Client Secret |
| `SF_URL` | Salesforce instance URL for PATCH updates (e.g., `https://eurostar--uat.sandbox.my.salesforce.com`) |

### getSquillsContracts.py
| Variable | Description |
|----------|-------------|
| `BASE_API_URL` | Sqills API base URL |
| `TOKEN_URL` | Sqills OAuth token endpoint |
| `API_USERNAME` | Sqills API username |
| `API_PASSWORD` | Sqills API password |
| `BASIC_AUTH` | Base64-encoded `client_id:client_secret` for Sqills Basic Auth |
| `SOURCE_BUCKET` | S3 bucket name |
| `SOURCE_PREFIX` | Prefix for input files (e.g., `transformed-data/`) |
| `DESTINATION_PREFIX` | Prefix for output files (e.g., `sqills-contract-gets/`) |