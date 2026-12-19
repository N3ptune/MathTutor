locals {
  # App Runner creates this log group itself; Terraform only attaches a filter to it.
  app_log_group = "/aws/apprunner/${var.apprunner_service_name}/${var.apprunner_service_id}/application"

  apprunner_dimensions = {
    ServiceName = var.apprunner_service_name
    ServiceID   = var.apprunner_service_id
  }
}

# --- Where alarms go ---

resource "aws_sns_topic" "alerts" {
  name = "${var.name_prefix}-alerts"

  tags = {
    Project = var.name_prefix
  }
}

# AWS emails a confirmation link after apply. Alarms only arrive once it's clicked.
resource "aws_sns_topic_subscription" "alerts_email" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# --- Monthly cost budget (covers the whole AWS account) ---

resource "aws_budgets_budget" "monthly" {
  name         = "${var.name_prefix}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.alert_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.alert_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.alert_email]
  }
}

# --- Grading failures ---

# The evaluate and proficiency-exam routes log these lines (with the OpenAI
# traceback right after) whenever grading throws.
resource "aws_cloudwatch_log_metric_filter" "grading_failures" {
  name           = "${var.name_prefix}-grading-failures"
  log_group_name = local.app_log_group
  pattern        = "?\"Evaluation failed\" ?\"Failed to submit proficiency exam\""

  metric_transformation {
    name      = "GradingFailures"
    namespace = "MathTutor"
    value     = "1"
  }
}

resource "aws_cloudwatch_metric_alarm" "grading_failures" {
  alarm_name          = "${var.name_prefix}-grading-failures"
  alarm_description   = "A student's work failed to grade. The App Runner application log shows the cause after \"Evaluation failed\" (for example a retired OpenAI model or no OpenAI credits)."
  namespace           = aws_cloudwatch_log_metric_filter.grading_failures.metric_transformation[0].namespace
  metric_name         = aws_cloudwatch_log_metric_filter.grading_failures.metric_transformation[0].name
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]

  tags = {
    Project = var.name_prefix
  }
}

# --- Backend 5xx responses ---

resource "aws_cloudwatch_metric_alarm" "backend_5xx" {
  alarm_name          = "${var.name_prefix}-backend-5xx"
  alarm_description   = "The backend returned a 5xx response. Check the App Runner application log."
  namespace           = "AWS/AppRunner"
  metric_name         = "5xxStatusResponses"
  dimensions          = local.apprunner_dimensions
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]

  tags = {
    Project = var.name_prefix
  }
}
