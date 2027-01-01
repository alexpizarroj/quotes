output "app_url" {
  description = "Open this to use the app."
  value       = aws_apigatewayv2_api.app.api_endpoint
}

output "google_redirect_uri" {
  description = "Must be among the Google client's authorized redirect URIs."
  value       = "${local.sign_in_url}/oauth2/idpresponse"
}
