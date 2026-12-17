# This override belongs only in a new, empty, disposable Roplu state.
resource "google_compute_instance" "host" {
  lifecycle {
    prevent_destroy = false
  }
}
