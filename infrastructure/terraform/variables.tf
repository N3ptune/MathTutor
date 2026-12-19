variable "aws_region" {
  description = "AWS region for all resources"
  type        = string
  default     = "us-east-1"
}

variable "project_name" {
  description = "Project name used for resource naming"
  type        = string
  default     = "mathtutor"
}

variable "environment" {
  description = "Deployment environment"
  type        = string
  default     = "prod"
}

variable "github_repo" {
  description = "GitHub repository in org/repo format for OIDC trust"
  type        = string
}

variable "alert_email" {
  description = "Email address for alarms and budget alerts (kept out of the public repo; CI passes it from a secret)"
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.alert_email))
    error_message = "alert_email must be an email address. In CI, set the ALERT_EMAIL repository secret."
  }
}

variable "monthly_budget_usd" {
  description = "Monthly AWS cost budget for the whole account, in USD"
  type        = number
  default     = 35
}
