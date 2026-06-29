terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

variable "region" { type = string }
variable "secret_arn" { type = string }
variable "ses_sender" { type = string }
variable "db_secret_name" { type = string }
variable "default_cc" {
  type    = string
  default = ""
}
variable "default_sql" {
  type    = string
  default = ""
}
variable "default_recipients" {
  type    = string
  default = ""
}
variable "default_subject" {
  type    = string
  default = ""
}
variable "default_body" {
  type    = string
  default = ""
}

provider "aws" {
  region = var.region
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "this" {
  name               = "sql-mail-handler"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "perms" {
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [var.secret_arn]
  }
  statement {
    actions   = ["ses:SendRawEmail"]
    resources = ["*"]
  }
  statement {
    actions   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["arn:aws:logs:*:*:*"]
  }
}

resource "aws_iam_role_policy" "this" {
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.perms.json
}

resource "aws_lambda_function" "this" {
  function_name    = "sql-mail-handler"
  role             = aws_iam_role.this.arn
  handler          = "handler.lambda_handler"
  runtime          = "python3.12"
  filename         = "${path.module}/../dist/function.zip"
  source_code_hash = filebase64sha256("${path.module}/../dist/function.zip")
  timeout          = 60
  memory_size      = 256

  environment {
    variables = {
      DB_SECRET_NAME     = var.db_secret_name
      SES_SENDER         = var.ses_sender
      DEFAULT_CC         = var.default_cc
      DEFAULT_SQL        = var.default_sql
      DEFAULT_RECIPIENTS = var.default_recipients
      DEFAULT_SUBJECT    = var.default_subject
      DEFAULT_BODY       = var.default_body
    }
  }
}
