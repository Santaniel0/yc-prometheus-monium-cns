variable "cloud_id" {
  description = "Yandex Cloud ID."
  type        = string
}

variable "folder_id" {
  description = "Yandex Cloud Folder ID where all resources are deployed."
  type        = string
}

variable "zone" {
  description = "Availability zone for the Compute Cloud VM and subnet."
  type        = string
  default     = "ru-central1-a"
}

variable "name_prefix" {
  description = "Prefix for all created Yandex Cloud resource names."
  type        = string
  default     = "prom2monium"
}

variable "subnet_cidr" {
  description = "IPv4 CIDR block for the observability VPC subnet."
  type        = string
  default     = "10.42.0.0/24"
}

variable "admin_cidr" {
  description = "Trusted IPv4 CIDR block (e.g. <your-ip>/32) allowed to access SSH (22), Order API (8000), and Legacy Prometheus (9090). Do not use 0.0.0.0/0 in production."
  type        = string

  validation {
    condition     = can(cidrnetmask(var.admin_cidr))
    error_message = "admin_cidr must be a valid IPv4 CIDR block such as 203.0.113.10/32 (avoid 0.0.0.0/0 in production)."
  }
}

variable "ssh_user" {
  description = "Linux username created by cloud-init on the observability VM."
  type        = string
  default     = "yc-user"
}

variable "ssh_public_key" {
  description = "SSH public key installed for ssh_user on the observability VM."
  type        = string
}

variable "vm_image_family" {
  description = "Standard image family for the observability VM."
  type        = string
  default     = "ubuntu-2204-lts"
}

variable "vm_preemptible" {
  description = "Use a preemptible VM to reduce lab cost (set false during long soak tests)."
  type        = bool
  default     = false
}

variable "vm_disk_type" {
  description = "Boot disk type for the observability VM (network-hdd or network-ssd)."
  type        = string
  default     = "network-hdd"
}

variable "vm_disk_size" {
  description = "Boot disk size in GB for the observability VM."
  type        = number
  default     = 20
}

variable "cns_topic_arn" {
  description = "ARN of the Yandex Cloud Notification Service topic created via scripts/setup_cns.py. Leave empty on the first apply, then pass the created ARN on the second apply."
  type        = string
  default     = ""
}

variable "function_zip_path" {
  description = "Path to the packaged Cloud Function ZIP archive built by scripts/package_function.py."
  type        = string
  default     = "../build/alert_router.zip"
}

variable "alert_router_log_level" {
  description = "Logging verbosity for the alert-router-to-cns Cloud Function."
  type        = string
  default     = "INFO"
}
