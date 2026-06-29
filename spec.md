# SQL-MAIL-HANDLER

## TARGET
A simple AWS Lambda function(python) that handle the wokrflow below:
- Connect to database(postgresql)
- Excute SQL(SELECT only) 
- Fetch SQL results in cvs, with proper header
- Zip the csv with password
- Send email with the zip, then another email with password

## DESIGN
- use least modules(boto3 for aws, pg8000 for db connection)
- metadata used for db connection stored in aws secrets manager
- subject, body, attachment(zip of cause), recipient, cc, senders for sending mail(ses raw mail)
- generate password locally, send it seperatlly
- general error handling

## TEST
- NO aws env for test, so you have to use mock or other tools
- pytest as default

## DEPLOY
- anything that can resolve the dependence(py8000 for example)
- terraform if needed

## TOOLS
- uv for all, in container(podman)
- NO local installation, all container(including terraform, uv, and others)

## REQUEST
- Clearfy everything before implemetation
- Loop until done
