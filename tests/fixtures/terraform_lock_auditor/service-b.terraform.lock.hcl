# This file is maintained automatically by "terraform init".
# Manual edits may be lost in future updates.
# Copied into a temp tree as service-b/.terraform.lock.hcl. The same providers as service-a on
# other release lines, which is the fleet-wide spread the report exists to show.

provider "registry.terraform.io/hashicorp/aws" {
  version     = "6.0.0"
  constraints = ">= 6.0.0"
  hashes = [
    "h1:lllllllllllllllllllllllllllllllllllllllllll=",
  ]
}

provider "registry.terraform.io/example-org/zero" {
  version     = "0.10.0"
  constraints = "~> 0.10"
  hashes = [
    "h1:mmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmm=",
  ]
}
