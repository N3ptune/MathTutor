variable "name_prefix" {
  description = "Prefix for resource names"
  type        = string
}

variable "alert_email" {
  description = "Email address that receives alarms and budget alerts"
  type        = string
  sensitive   = true
}

variable "monthly_budget_usd" {
  description = "Monthly AWS cost budget for the whole account, in USD"
  type        = number
}

variable "apprunner_service_name" {
  description = "App Runner backend service name"
  type        = string
}

variable "apprunner_service_id" {
  description = "App Runner backend service ID (part of its log group name and metric dimensions)"
  type        = string
}
