sequenceDiagram
    autonumber

    participant Scheduler as Scheduler
    participant Scheduler as Scheduler
    participant SF as Salesforce API
    participant Mapper as JSON Transformer
    participant SQ as Sqills API

    %% 1. Scheduled Trigger
    Scheduler ->> Scheduler: Trigger scheduled request

    %% 2. Query Salesforce
    Scheduler ->> SF: GET /services/data/.../query?q=SOQL
    SF -->> Scheduler: JSON response (Contract/Tariff Details)

    alt Salesforce Error
        SF -->> Scheduler: 4xx/5xx (Bad Request, Unavailable, Timeout)
        Scheduler ->> Scheduler: Log error & retry/failure notification
    end

    %% 3. Transform JSON
    Scheduler ->> Mapper: Convert Salesforce JSON → Sqills JSON
    Mapper -->> Scheduler: Transformed Sqills request payload

    alt Transformation Error
        Mapper -->> Scheduler: Invalid structure / missing fields
        Scheduler ->> Scheduler: Log transformation error/failure notification
    end

    %% 4. Push to Sqills
    Scheduler ->> SQ: POST /Tariff update (Sqills JSON)  

    alt Sqills Error
        SQ -->> Scheduler: 4xx/5xx (Bad Request, System Down, Network Error)
        Scheduler ->> Scheduler: Log error & retry/failure notification
    end

    %% 5. Success Path
    SQ -->> Scheduler: Success confirmation
