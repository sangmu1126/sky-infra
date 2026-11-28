variable "sky_db_archive_frozen" {
  description = "Block DB infrastructure changes while the personal DBs are archived."
  type        = bool
  default     = false
}

variable "sky_db_restore_snapshots" {
  description = "Original personal Sky snapshot identifiers for explicit recovery."
  type        = object({ state = string, workload = string })
  default     = { state = null, workload = null }
  validation {
    condition = (var.sky_db_restore_snapshots.state == null && var.sky_db_restore_snapshots.workload == null) || (
      can(regex("^sky-personal-state-archive-[0-9]{8}$", var.sky_db_restore_snapshots.state)) &&
      can(regex("^sky-personal-workload-pool-archive-[0-9]{8}$", var.sky_db_restore_snapshots.workload))
    )
    error_message = "Provide exact archive snapshots for both personal Sky databases."
  }
}
