terraform {
  required_version = ">= 1.15"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 6.23" }
  }
}

variable "region" { default = "ap-south-1" }
variable "email" { description = "Where spending alerts go" }

provider "aws" { region = var.region }

# Credits hide real usage, so count spending before credits are applied.
resource "aws_budgets_budget" "guard" {
  name         = "leaktrace"
  budget_type  = "COST"
  limit_amount = "10"
  limit_unit   = "USD"
  time_unit    = "MONTHLY"
  cost_types { include_credit = false }

  dynamic "notification" {
    for_each = [20, 50, 100]
    content {
      comparison_operator        = "GREATER_THAN"
      notification_type          = "ACTUAL"
      threshold                  = notification.value
      threshold_type             = "PERCENTAGE"
      subscriber_email_addresses = [var.email]
    }
  }
}

resource "aws_ecr_repository" "app" {
  name         = "leaktrace"
  force_delete = true
}

data "aws_ecr_image" "app" {
  repository_name = aws_ecr_repository.app.name
  image_tag       = "latest"
}

resource "aws_s3_bucket" "papers" {
  bucket_prefix = "leaktrace-papers-"
  force_destroy = true
}

# Word positions of the public sample paper. Real demo papers are only ever stored locked.
resource "aws_s3_object" "sample" {
  bucket      = aws_s3_bucket.papers.id
  key         = "words.json"
  source      = "out/words.json"
  source_hash = filemd5("out/words.json")
}

resource "aws_dynamodb_table" "exams" {
  name         = "leaktrace-exams"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"
  dynamic "attribute" {
    for_each = ["pk", "sk"]
    content {
      name = attribute.value
      type = "S"
    }
  }
}

resource "aws_cloudwatch_log_group" "app" {
  name              = "/aws/lambda/leaktrace"
  retention_in_days = 14
}

resource "aws_iam_role" "app" {
  name = "leaktrace-lambda"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" } }]
  })
}

resource "aws_iam_role_policy" "app" {
  role = aws_iam_role.app.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject"], Resource = "${aws_s3_bucket.papers.arn}/*" },
      { Effect = "Allow", Action = ["dynamodb:PutItem", "dynamodb:Query"], Resource = aws_dynamodb_table.exams.arn },
      { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = "${aws_cloudwatch_log_group.app.arn}:*" },
    ]
  })
}

resource "aws_lambda_function" "app" {
  function_name = "leaktrace"
  role          = aws_iam_role.app.arn
  package_type  = "Image"
  image_uri     = data.aws_ecr_image.app.image_uri
  memory_size   = 3008
  timeout       = 29
  environment {
    variables = { BUCKET = aws_s3_bucket.papers.id, TABLE = aws_dynamodb_table.exams.name }
  }
  depends_on = [aws_iam_role_policy.app, aws_s3_object.sample]
}

resource "aws_apigatewayv2_api" "app" {
  name          = "leaktrace"
  protocol_type = "HTTP"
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

# The page is public, so the rate limit stops a stranger from using up the credits.
resource "aws_apigatewayv2_stage" "app" {
  api_id      = aws_apigatewayv2_api.app.id
  name        = "$default"
  auto_deploy = true
  default_route_settings {
    throttling_rate_limit  = 5
    throttling_burst_limit = 15
  }
}

resource "aws_lambda_permission" "api" {
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.app.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.app.execution_arn}/*/*"
}

resource "aws_iam_role" "training" {
  name = "leaktrace-training"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "sagemaker.amazonaws.com" } }]
  })
}

resource "aws_iam_role_policy" "training" {
  role = aws_iam_role.training.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject"], Resource = "${aws_s3_bucket.papers.arn}/training/*" },
      { Effect = "Allow", Action = "s3:ListBucket", Resource = aws_s3_bucket.papers.arn },
      { Effect = "Allow", Action = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"], Resource = "arn:aws:logs:*:*:log-group:/aws/sagemaker/*" },
      { Effect = "Allow", Action = "cloudwatch:PutMetricData", Resource = "*" },
      { Effect = "Allow", Action = ["ecr:GetAuthorizationToken", "ecr:BatchCheckLayerAvailability", "ecr:GetDownloadUrlForLayer", "ecr:BatchGetImage"], Resource = "*" },
    ]
  })
}

output "repo" { value = aws_ecr_repository.app.repository_url }
output "url" { value = aws_apigatewayv2_stage.app.invoke_url }
output "region" { value = var.region }
output "bucket" { value = aws_s3_bucket.papers.id }
output "training_role" { value = aws_iam_role.training.arn }
