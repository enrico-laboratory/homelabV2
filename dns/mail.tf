# Mail domains on Purelymail (purelymail.com/docs/domainDocs). One entry per domain; the
# map keys are part of the resource addresses, so never rename them (that would recreate
# the records). A subdomain is handled like a domain: its records go on the subdomain.
variable "purelymail_ownership" {
  description = "Ownership TXT value per domain key, from Purelymail's domain page (public in DNS)"
  type        = map(string)
}

# The root domain moves from Google Workspace in two steps. Now (Purelymail only adds a
# domain whose DNS check passes): Purelymail's MX at priority 50 next to Google's MX
# records (1-10, made by hand in Cloudflare, not in Terraform), so Google keeps receiving;
# one SPF for both providers, so Google-sent mail passes SPF and Purelymail's DMARC
# (p=reject). Cutover: delete Google's MX by hand, then drop _spf.google.com from the SPF.
locals {
  zone = "enricoruggieri.com"
  purelymail_domains = {
    # custos sends sign-in links and invitations from noreply@ (custos D195). Not on
    # custos.enricoruggieri.com itself: that name is a CNAME (ops, later the tunnel).
    custos = { fqdn = "mail.custos.${local.zone}", mx_spf = true, spf = null }
    # info@enricoruggieri.com, moving from Google Workspace (see the top of this file)
    root = { fqdn = local.zone, mx_spf = true, spf = "v=spf1 include:_spf.google.com include:_spf.purelymail.com ~all" }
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

# Purelymail's DMARC policy is p=reject: every provider that sends for the domain must be
# in its SPF (or sign with aligned DKIM), or its mail is rejected.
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
  content  = coalesce(each.value.spf, "v=spf1 include:_spf.purelymail.com ~all")
  ttl      = 300
}

# The root's SPF was made by hand in Cloudflare (v=spf1 +a +mx +ip4:162.241.216.17 ~all);
# taken over here so it is changed in place, never doubled. Can be removed once applied.
import {
  to = cloudflare_record.spf["root"]
  id = "${var.cloudflare_zone_id}/062b701379d55a4bcc284c34f0ae0466"
}
