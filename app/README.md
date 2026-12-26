# Quotes app with accounts

People sign in with Google, keep a private collection and get a quote of the day that changes at 3 pm in their time zone. The words used here are defined in the [glossary](../GLOSSARY.md), and the main choices are explained in [docs/adr](../docs/adr).

It is one Lambda function ([`quotes_app`](quotes_app)) behind an API Gateway address, with its data in one DynamoDB table and Google sign-in through Cognito. [`terraform`](terraform) describes all of it.

## Set it up

You need a Mac or Linux computer, an AWS account and a Google account. Steps 1 to 5 are done once.

### 1. Install the tools

```bash
brew install awscli uv
brew install hashicorp/tap/terraform
```

`aws --version` must be 2.32 or later, and `terraform version` 1.11 or later.

### 2. Sign in to the right AWS account

```bash
aws login --profile quotes
export AWS_PROFILE=quotes
aws sts get-caller-identity --query Account --output text
```

Choose `us-east-1` if it asks for a region. The browser may offer an account you are already signed in to, so check that the last command prints the id of the account you mean to use. Set `AWS_PROFILE` again in each new terminal.

### 3. Make a private place for Terraform's state

Terraform remembers what it created in a file that also contains the Google client secret. This keeps the file in a private bucket:

```bash
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
aws s3api create-bucket --region us-east-1 --bucket "quotes-terraform-$ACCOUNT"
aws s3api put-bucket-versioning --bucket "quotes-terraform-$ACCOUNT" --versioning-configuration Status=Enabled
aws s3api put-public-access-block --bucket "quotes-terraform-$ACCOUNT" --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
```

### 4. Create the Google sign-in client

First choose a sign-in name, such as `quotes-` and a few random letters. No other AWS customer in the region can have it, and it can't contain `aws`, `amazon` or `cognito`.

1. In the [Google Cloud console](https://console.cloud.google.com/), create a project.
2. Open [Google Auth Platform](https://console.cloud.google.com/auth/overview) and choose **Get started**. Enter an app name and your email, and choose **External** as the audience.
3. Under **Clients**, choose **Create client**, then **Web application**.
4. Under **Authorized redirect URIs**, add this address with your sign-in name in it:

   ```
   https://YOUR-SIGN-IN-NAME.auth.us-east-1.amazoncognito.com/oauth2/idpresponse
   ```

5. Choose **Create**, and copy the client ID and the client secret. Google shows the secret only once.

### 5. Fill in the settings

```bash
cd app/terraform
cp terraform.tfvars.example terraform.tfvars
cp backend.hcl.example backend.hcl
```

Fill in both files. Git ignores them, and they must stay out of the repository.

### 6. Create everything

```bash
terraform init -backend-config=backend.hcl
sh ../build.sh
terraform apply
```

Terraform lists what it will create and waits for you to type `yes`. When it finishes it prints `app_url`, the address of the app. Check that `google_redirect_uri` is the address you gave Google.

If signing in fails with `redirect_uri_mismatch`, compare the two addresses. A change on Google's side can take from five minutes to a few hours to work.

## Day to day

- **Release a change:** run `sh ../build.sh`, then `terraform apply`, from `app/terraform`.
- **Invite or remove someone:** edit `invited_emails` in `terraform.tfvars` and run `terraform apply`. Someone who is removed is signed out and their widget link stops working. Their quotes are kept, in case they are invited again.
- **See errors:** `aws logs tail /aws/lambda/quotes --since 1h`
- **Costs:** an email warns you when the month's bill for the whole AWS account passes $0.50 and $1. It doesn't stop anything.
- **Recover data:** DynamoDB can restore the table to any moment in the last 35 days, as a new table.

Terraform refuses to delete the table, the Cognito user pool or the API Gateway address. Losing them would lose the quotes, the accounts or everyone's widget links.

## Tests

[`tests/test_app.py`](../tests/test_app.py) sends the app the same events API Gateway does, with DynamoDB and Cognito simulated. It runs with the repository's other checks.
