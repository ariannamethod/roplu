# This override belongs only in a new, empty, disposable Roplu state.
resource "oci_core_instance" "host" {
  lifecycle {
    prevent_destroy = false
  }
}
