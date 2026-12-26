variable "aws_account_id" {
  description = "The only AWS account Terraform may change."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "An AWS account id has 12 digits."
  }
}

variable "sign_in_name" {
  description = "First part of the sign-in address. No other AWS customer in the region can have it."
  type        = string

  validation {
    condition = (
      can(regex("^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$", var.sign_in_name)) &&
      !can(regex("aws|amazon|cognito", var.sign_in_name))
    )
    error_message = "Use lowercase letters, digits and hyphens, without aws, amazon or cognito."
  }
}

variable "google_client_id" {
  type = string
}

variable "google_client_secret" {
  type      = string
  sensitive = true
}

variable "invited_emails" {
  description = "The Google accounts that may sign in."
  type        = set(string)
}

variable "alert_email" {
  description = "Gets an email when the month's AWS bill passes $0.50 and $1."
  type        = string
}
