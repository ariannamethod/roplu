# Google Compute Engine · one private host

Run the [account-free review](../README.md) with `--only gcp`. The
[tests](tests/host.tftest.hcl) cover disabled creation, an opted-in VM,
a rejected image family and a malformed subnet name.

The [Google 7.15.0 instance resource](https://github.com/hashicorp/terraform-provider-google/blob/v7.15.0/website/docs/r/compute_instance.html.markdown)
uses an existing project and subnet. Supply the following fields in `target`.

| Field | Input |
| --- | --- |
| `project_id`, `zone`, `machine_type` | Approved project ID, zonal placement and compatible machine type. The region is the zone without its last letter and hyphen. |
| `subnetwork_name` | Name of an existing subnet in that project and region. Review associated routes and firewall rules. |
| `image` | Specific [Compute Engine image](https://docs.cloud.google.com/compute/docs/images) path `projects/IMAGE_PROJECT/global/images/IMAGE_NAME`. Verify the image identity independently and avoid reused names. |
| `node_id` | Unique lowercase VM name beginning with a letter and ending in a letter or digit, up to 63 characters. Interior hyphens are allowed. |

The recipe requests an IPv4-only NIC without an external access
configuration, no IP forwarding and a balanced boot disk configured for
deletion with the VM. Review [OS Login](https://docs.cloud.google.com/compute/docs/oslogin/set-up-oslogin)
access in advance. The VM enables OS Login and blocks project SSH keys.
The image must support [Shielded VM](https://docs.cloud.google.com/compute/shielded-vm/docs/modifying-shielded-vm)
Secure Boot, vTPM and integrity monitoring. Check project metadata and
organizational policies before use. The recipe adds no startup script or
service account block.

Use the [shared review and retirement procedure](../README.md) before
opting in. Creation of a host does not register a worker.
