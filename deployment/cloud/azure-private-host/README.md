# Azure · one private Linux VM

Run the [account-free review](../README.md) with `--only azure`. The
[tests](tests/host.tftest.hcl) cover default and enabled plans, a
subscription mismatch and a rejected public key value.

The [AzureRM 4.57.0 Linux VM](https://github.com/hashicorp/terraform-provider-azurerm/blob/v4.57.0/website/docs/r/linux_virtual_machine.html.markdown)
uses an existing resource group and network. The provider disables automatic
resource provider registration. Verify that Compute and Network are already
available in the approved subscription.

| Field in `target` | Input |
| --- | --- |
| `tenant_id`, `subscription_id` | Expected Microsoft Entra tenant and subscription as lowercase UUIDs. |
| `resource_group_name`, `location`, `size` | Existing resource group, region code and supported `Standard_` VM size. |
| `source_image_id` | Full [Compute Gallery](https://learn.microsoft.com/en-us/azure/virtual-machines/shared-image-galleries) image version ID ending in `/versions/MAJOR.MINOR.PATCH`. Use a generalized Linux Generation 2 image with [Trusted Launch](https://learn.microsoft.com/en-us/azure/virtual-machines/trusted-launch) support for Secure Boot and vTPM. |
| `subnet_id`, `network_security_group_id` | Full Azure resource IDs for the approved subnet and restricted [network security group](https://learn.microsoft.com/en-us/azure/virtual-network/network-security-groups-overview). The subnet, NSG and gallery version must share the selected subscription. |
| `admin_public_key` | A reviewed Ed25519 **public** key, `ssh-ed25519` followed by a space and the encoded key, without a trailing comment. The fixture contains a zero-filled test value. Use your own public key. |
| `node_id` | Unique lowercase VM name beginning with a letter, up to 57 characters. Use letters, digits and interior hyphens. |

The root creates a [network interface](https://github.com/hashicorp/terraform-provider-azurerm/blob/v4.57.0/website/docs/r/network_interface.html.markdown)
with dynamic private IPv4, no public IP resource and forwarding disabled.
The [NSG association](https://github.com/hashicorp/terraform-provider-azurerm/blob/v4.57.0/website/docs/r/network_interface_security_group_association.html.markdown)
must complete before VM creation. Check subnet rules and
[outbound access](https://learn.microsoft.com/en-us/azure/virtual-network/ip-services/default-outbound-access).
The VM uses the supplied public key for `ropluadmin`, disables password
authentication and uses a Standard SSD OS disk. Keep the private key outside
Terraform. Follow the [shared review and retirement procedure](../README.md).
