# Use only a preapproved private subnet, key pair and SSH-restricted security group.
terraform {
  required_version = "~> 1.13.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "= 5.100.0"
    }
  }
}

variable "worker_count" {
  type = number
}

variable "site" {
  type = object({
    account_id        = string
    region            = string
    subnet_id         = string
    security_group_id = string
    key_name          = string
    ami               = string
    instance_type     = string
    prefix            = string
    private_ips       = list(string)
  })
}

provider "aws" {
  region              = var.site.region
  allowed_account_ids = [var.site.account_id]
}

locals {
  aliases = [for i in range(var.worker_count) : format("%s-%03d", var.site.prefix, i)]
}

resource "aws_instance" "worker" {
  count                       = var.worker_count
  ami                         = var.site.ami
  instance_type               = var.site.instance_type
  key_name                    = var.site.key_name
  subnet_id                   = var.site.subnet_id
  vpc_security_group_ids      = [var.site.security_group_id]
  private_ip                  = var.site.private_ips[count.index]
  associate_public_ip_address = false
  tags                        = { Name = local.aliases[count.index] }

  root_block_device {
    encrypted             = true
    delete_on_termination = true
  }

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
}

output "ssh_aliases" {
  value = local.aliases
}
