# This override belongs only in a new, empty, disposable Roplu state.
resource "aws_instance" "host" {
  lifecycle {
    prevent_destroy = false
  }
}
