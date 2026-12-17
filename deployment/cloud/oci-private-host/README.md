# Oracle Cloud Infrastructure · one Arm VM

Run the [account-free review](../README.md) with `--only oci`. The
[tests](tests/host.tftest.hcl) cover default and enabled plans, mismatched
region components and a rejected image identifier.

The [OCI 7.32.0 instance resource](https://github.com/oracle/terraform-provider-oci/blob/v7.32.0/website/docs/r/core_instance.html.markdown)
uses the [Ampere A1 Flex shape](https://docs.oracle.com/en-us/iaas/Content/Compute/References/computeshapes.htm)
with one OCPU and 6 GB memory. Check quota, shape availability and price.
This example makes no free-tier assumption.

| Field in `target` | Input |
| --- | --- |
| `region`, `compartment_id`, `availability_domain` | A commercial OCI region, an existing compartment OCID and the exact availability domain name for that tenancy. Confirm the tenancy independently. |
| `image_id` | Reviewed Linux ARM64 image OCID with compatible boot and private administration support. |
| `subnet_id`, `nsg_id` | Existing private subnet and network security group OCIDs in the same VCN. The three regional OCIDs must carry the same region component. Verify it corresponds to the selected region. |
| `node_id` | Unique lowercase display name beginning with a letter, up to 63 characters. Use letters, digits and interior hyphens. |

The VNIC explicitly declines a public IPv4 address and IPv6 assignment.
Check [network rules](https://docs.oracle.com/en-us/iaas/Content/Network/Concepts/securityrules.htm)
on both the subnet and the security group. The instance disables legacy
[metadata endpoints](https://docs.oracle.com/en-us/iaas/Content/Compute/Tasks/gettingmetadata.htm)
and requests [in-transit encryption](https://docs.oracle.com/en-us/iaas/Content/Compute/Tasks/enable-intransit-encryption.htm)
for paravirtualized storage. Verify image compatibility and an independent
private management path. No SSH key or initialization script is injected.
The boot volume is configured for deletion on termination. Back up first
and follow the [shared review and retirement procedure](../README.md).
