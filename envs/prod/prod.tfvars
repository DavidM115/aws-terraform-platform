# Same region as the S3 backend
aws_region = "us-west-2"

project = "aws-tf-platform"

environment = "prod"

vpc_cidr = "10.2.0.0/16"

single_nat_gateway = false

instance_type = "t3.micro"

# Storage variable inputs
force_destroy = false

log_retention_days = 10

noncurrent_object_retention_days = 5