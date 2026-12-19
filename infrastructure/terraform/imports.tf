# The CI role can't write IAM, so this policy was put on the role directly
# (same name and JSON as module.iam). This adopts it into state so CI's
# plan shows no IAM change. Safe to delete once it has been applied.
import {
  to = module.iam.aws_iam_role_policy.monitoring_deploy
  id = "mathtutor-prod-github-actions:mathtutor-prod-monitoring-deploy"
}
