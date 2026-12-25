# Offline lifecycle exercise only. The returned aliases are placeholders.
terraform {
  required_version = "~> 1.13.0"
}

variable "worker_count" {
  type = number
}

resource "terraform_data" "worker" {
  count = var.worker_count
  input = format("demo-%03d", count.index)
}

output "ssh_aliases" {
  value = terraform_data.worker[*].input
}
