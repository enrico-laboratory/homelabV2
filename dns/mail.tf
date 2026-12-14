# Mail domains on Purelymail (purelymail.com/docs/domainDocs). One entry per domain; the
# map keys are part of the resource addresses, so never rename them (that would recreate
# the records). A subdomain is handled like a domain: its records go on the subdomain.
variable "purelymail_ownership" {
  description = "Ownership TXT value per domain key, from Purelymail's domain page (public in DNS)"
  type        = map(string)
}

# MX, SPF and DMARC of the root domain are created only at the cutover from Google Workspace,
# after the Google MX records and the old SPF were removed by hand in Cloudflare (two SPF
# records would be invalid). Until then the root has only the ownership TXT and DKIM.
variable "mail_cutover" {
  type    = bool
  default = false
}

locals {
  zone = "enricoruggieri.com"
  purelymail_domains = {
    # custos sends sign-in links and invitations from noreply@ (custos D195). Not on
    # custos.enricoruggieri.com itself: that name is a CNAME (ops, later the tunnel).
    custos = { fqdn = "mail.custos.${local.zone}", mx_spf = true }
    # info@enricoruggieri.com, moving from Google Workspace
    root = { fqdn = local.zone, mx_spf = var.mail_cutover }
  }
  purelymail_dkim = merge([
    for k, d in local.purelymail_domains : {
      for i in [1, 2, 3] : "${k}-${i}" => {
        name   = "purelymail${i}._domainkey.${d.fqdn}"
        target = "key${i}.dkimroot.purelymail.com"
      }
    }
  ]...)
  purelymail_mx_spf = { for k, d in local.purelymail_domains : k => d if d.mx_spf }
}

resource "cloudflare_record" "purelymail_ownership" {
  for_each = local.purelymail_domains
  zone_id  = var.cloudflare_zone_id
  name     = each.value.fqdn
  type     = "TXT"
  content  = var.purelymail_ownership[each.key]
  ttl      = 3600
}

resource "cloudflare_record" "purelymail_dkim" {
  for_each = local.purelymail_dkim
  zone_id  = var.cloudflare_zone_id
  name     = each.value.name
  type     = "CNAME"
  content  = each.value.target
  ttl      = 3600
  proxied  = false
}

# Purelymail's DMARC policy is p=reject: on a domain whose mail still leaves through
# another provider (the root before the cutover: Google, no aligned DKIM, not in the SPF)
# it would get that mail rejected. So DMARC follows the MX/SPF switch.
resource "cloudflare_record" "purelymail_dmarc" {
  for_each = local.purelymail_mx_spf
  zone_id  = var.cloudflare_zone_id
  name     = "_dmarc.${each.value.fqdn}"
  type     = "CNAME"
  content  = "dmarcroot.purelymail.com"
  ttl      = 3600
  proxied  = false
}

# MX also for a send-only domain: bounces reach the mailbox, and Purelymail's check wants it
resource "cloudflare_record" "purelymail_mx" {
  for_each = local.purelymail_mx_spf
  zone_id  = var.cloudflare_zone_id
  name     = each.value.fqdn
  type     = "MX"
  content  = "mailserver.purelymail.com"
  priority = 50
  ttl      = 300
}

resource "cloudflare_record" "spf" {
  for_each = local.purelymail_mx_spf
  zone_id  = var.cloudflare_zone_id
  name     = each.value.fqdn
  type     = "TXT"
  content  = "v=spf1 include:_spf.purelymail.com ~all"
  ttl      = 300
}
