# Use a private subnet, OS Login and a firewall tag restricted to the launch host.
terraform {
  required_version = "~> 1.13.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "= 6.50.0"
    }
  }
}

variable "worker_count" {
  type = number
}

variable "site" {
  type = object({
    project      = string
    zone         = string
    subnetwork   = string
    worker_tag   = string
    image        = string
    machine_type = string
    prefix       = string
    private_ips  = list(string)
  })
}

provider "google" {
  project = var.site.project
  zone    = var.site.zone
}

locals {
  aliases = [for i in range(var.worker_count) : format("%s-%03d", var.site.prefix, i)]
}

resource "google_compute_instance" "worker" {
  count        = var.worker_count
  name         = local.aliases[count.index]
  machine_type = var.site.machine_type
  tags         = [var.site.worker_tag]
  metadata = {
    enable-oslogin         = "TRUE"
    block-project-ssh-keys = "TRUE"
  }

  boot_disk {
    auto_delete = true
    initialize_params {
      image = var.site.image
    }
  }

  network_interface {
    subnetwork = var.site.subnetwork
    network_ip = var.site.private_ips[count.index]
  }
}

output "ssh_aliases" {
  value = local.aliases
}
