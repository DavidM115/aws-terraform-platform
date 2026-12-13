variable "vpc_cidr" {
  type        = string
  description = "A /16 cidr block from which the subnets are derived from."

  validation {
    # Host 0 exists in every range
    condition = can(cidrhost(var.vpc_cidr, 0)) ? (
      tonumber(split("/", var.vpc_cidr)[1]) == 16 &&
      startswith(cidrhost(var.vpc_cidr, 0), "10.") &&
      cidrhost(var.vpc_cidr, 0) == split("/", var.vpc_cidr)[0]
    ) : false
    error_message = "Must be a valid /16 network address (no host bits) inside 10.0.0.0/8 (for example 10.1.0.0/16) since the module's subnet math adds 8 bits to make /24 subnets."
  }
}

variable "project" {
  description = "Short project name, used as a prefix in resource names."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9-]{3,30}$", var.project))
    error_message = "project name must be 3-30 characters: lowercase letters, numbers, and hyphens only."
  }
}

variable "environment" {
  type        = string
  description = "The deployment environment (e.g., dev, prod)"
}

variable "single_nat_gateway" {
  description = "true: one shared NAT gateway (cheaper, but one AZ outage cuts off the private subnets). false: one NAT gateway per AZ (more resilient, costs more)."
  type        = bool
}
