terraform {
  required_version = ">= 1.15" # The first that accepts `aws login` for the state bucket.

  required_providers {
    aws     = { source = "hashicorp/aws", version = "~> 6.75" }
    archive = { source = "hashicorp/archive", version = "~> 2.8" }
  }

  # The bucket and the AWS account come from backend.hcl, which stays out of the repository.
  backend "s3" {
    key          = "quotes-app.tfstate"
    region       = "us-east-1"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region              = "us-east-1"
  allowed_account_ids = [var.aws_account_id] # Refuses to touch any other account.

  default_tags {
    tags = { app = "quotes" }
  }
}

locals {
  sign_in_url = "https://${aws_cognito_user_pool_domain.sign_in.domain}.auth.us-east-1.amazoncognito.com"
}

# Storage

resource "aws_dynamodb_table" "quotes" {
  name         = "quotes"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "PK"
  range_key    = "SK"

  attribute {
    name = "PK"
    type = "S"
  }

  attribute {
    name = "SK"
    type = "S"
  }

  ttl {
    attribute_name = "expires"
    enabled        = true
  }

  point_in_time_recovery {
    enabled = true
  }

  deletion_protection_enabled = true

  lifecycle {
    prevent_destroy = true
  }
}

# The app

data "archive_file" "app" {
  type             = "zip"
  output_path      = "${path.module}/app.zip"
  output_file_mode = "0644"

  # boto3 comes with Lambda, so the app's own files are all it needs.
  dynamic "source" {
    for_each = fileset("${path.module}/..", "quotes_app/*.{py,css}")

    content {
      filename = source.value
      content  = file("${path.module}/../${source.value}")
    }
  }
}

resource "aws_lambda_function" "app" {
  function_name    = "quotes"
  role             = aws_iam_role.app.arn
  filename         = data.archive_file.app.output_path
  source_code_hash = data.archive_file.app.output_base64sha256
  handler          = "quotes_app.handler.handle"
  runtime          = "python3.14"
  architectures    = ["arm64"]
  memory_size      = 512
  timeout          = 20

  environment {
    variables = {
      TABLE          = aws_dynamodb_table.quotes.name
      SIGN_IN_URL    = local.sign_in_url
      ISSUER         = "https://${aws_cognito_user_pool.people.endpoint}"
      CLIENT_ID      = aws_cognito_user_pool_client.app.id
      INVITED_EMAILS = jsonencode(var.invited_emails)
    }
  }

  depends_on = [aws_cloudwatch_log_group.app]
}

resource "aws_cloudwatch_log_group" "app" {
  name              = "/aws/lambda/quotes"
  retention_in_days = 14
}

resource "aws_iam_role" "app" {
  name = "quotes-app"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "app" {
  name = "app"
  role = aws_iam_role.app.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
        ]
        Resource = aws_dynamodb_table.quotes.arn
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.app.arn}:*"
      },
    ]
  })
}

# The web address

resource "aws_apigatewayv2_api" "app" {
  name          = "quotes"
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_stage" "app" {
  api_id      = aws_apigatewayv2_api.app.id
  name        = "$default"
  auto_deploy = true

  # Turns away floods of requests, which would otherwise be billed.
  default_route_settings {
    throttling_rate_limit  = 10
    throttling_burst_limit = 50
  }
}

resource "aws_apigatewayv2_integration" "app" {
  api_id                 = aws_apigatewayv2_api.app.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.app.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "app" {
  api_id    = aws_apigatewayv2_api.app.id
  route_key = "$default"
  target    = "integrations/${aws_apigatewayv2_integration.app.id}"
}

resource "aws_lambda_permission" "web" {
  statement_id  = "api-gateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.app.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.app.execution_arn}/*"
}

# Signing in with Google

resource "aws_cognito_user_pool" "people" {
  name                = "quotes"
  user_pool_tier      = "ESSENTIALS" # The cheapest with managed login.
  deletion_protection = "ACTIVE"

  admin_create_user_config {
    allow_admin_create_user_only = true # No passwords, only Google.
  }

  lifecycle {
    prevent_destroy = true # Accounts are stored under the ids it gives people.
  }
}

resource "aws_cognito_user_pool_domain" "sign_in" {
  domain       = var.sign_in_name
  user_pool_id = aws_cognito_user_pool.people.id

  # Managed login, the newer version. Only this one passes on the request to let people choose
  # among their Google accounts.
  managed_login_version = 2
}

resource "aws_cognito_managed_login_branding" "sign_in" {
  user_pool_id                = aws_cognito_user_pool.people.id
  client_id                   = aws_cognito_user_pool_client.app.id
  use_cognito_provided_values = true
}

resource "aws_cognito_identity_provider" "google" {
  user_pool_id  = aws_cognito_user_pool.people.id
  provider_name = "Google"
  provider_type = "Google"

  provider_details = {
    client_id        = var.google_client_id
    client_secret    = var.google_client_secret
    authorize_scopes = "openid email"
  }

  attribute_mapping = {
    username       = "sub"
    email          = "email"
    email_verified = "email_verified"
  }

  lifecycle {
    # Cognito fills in Google's addresses itself.
    ignore_changes = [
      provider_details["attributes_url"],
      provider_details["attributes_url_add_attributes"],
      provider_details["authorize_url"],
      provider_details["oidc_issuer"],
      provider_details["token_request_method"],
      provider_details["token_url"],
    ]
  }
}

resource "aws_cognito_user_pool_client" "app" {
  name         = "app"
  user_pool_id = aws_cognito_user_pool.people.id

  supported_identity_providers         = [aws_cognito_identity_provider.google.provider_name]
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid", "email"]
  callback_urls                        = ["${aws_apigatewayv2_api.app.api_endpoint}/callback"]
  logout_urls                          = ["${aws_apigatewayv2_api.app.api_endpoint}/"]
}

# A warning if the bill grows. It doesn't stop anything.

resource "aws_budgets_budget" "monthly" {
  name         = "quotes"
  budget_type  = "COST"
  time_unit    = "MONTHLY"
  limit_amount = "1"
  limit_unit   = "USD"

  notification {
    notification_type          = "ACTUAL"
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    subscriber_email_addresses = [var.alert_email]
  }
}
