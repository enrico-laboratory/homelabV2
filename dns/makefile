SOPS_KEY_PATH := /Users/$(USER)/.sops/age_key.txt
PUBLIC_KEY := $(shell age-keygen -y $(SOPS_KEY_PATH))

TFVARS_FILE := terraform.tfvars
ENCRYPTED_FILE := $(TFVARS_FILE).enc
DECRYPTED_FILE := $(TFVARS_FILE).decrypted

encrypt_tfvars:
	@sops --age "$(PUBLIC_KEY)" \
		  -e $(TFVARS_FILE) > $(ENCRYPTED_FILE)

decrypt_tfvars:
	SOPS_AGE_KEY_FILE=$(SOPS_KEY_PATH) sops -d $(ENCRYPTED_FILE) > $(DECRYPTED_FILE)

# The state is local and gitignored: it exists only in the main checkout. From a worktree,
# plan against it with: make plan args="-state=<main checkout>/dns/terraform.tfstate"
# The decrypted tfvars go to a temp file that is always removed.
plan apply:
	@tmpfile=$$(mktemp) && \
	SOPS_AGE_KEY_FILE=$(SOPS_KEY_PATH) sops -d $(ENCRYPTED_FILE) > $$tmpfile && \
	terraform $@ -lock=false -var-file=$$tmpfile $(args); \
	rc=$$?; rm -f $$tmpfile; exit $$rc

.PHONY: encrypt_tfvars decrypt_tfvars plan apply

