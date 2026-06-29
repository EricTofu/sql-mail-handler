IMAGE    := sql-mail-handler-dev
PODMAN   := podman
MOUNT    := -v $(PWD):/app:Z -w /app
TF_IMG   := docker.io/hashicorp/terraform:latest
# Mount the whole repo so the Lambda zip at dist/ is reachable from infra/
# via the relative path the Terraform config uses (../dist/function.zip).
TF_MOUNT := -v $(PWD):/app:Z -w /app/infra

.PHONY: image test build tf-init tf-validate tf-plan tf-apply

image:
	$(PODMAN) build -t $(IMAGE) -f Containerfile .

test: image
	$(PODMAN) run --rm $(MOUNT) $(IMAGE) pytest -v

build: image
	$(PODMAN) run --rm $(MOUNT) $(IMAGE) sh scripts/build_zip.sh

tf-init:
	$(PODMAN) run --rm $(TF_MOUNT) $(TF_IMG) init

tf-validate:
	$(PODMAN) run --rm $(TF_MOUNT) $(TF_IMG) validate

tf-plan:
	$(PODMAN) run --rm $(TF_MOUNT) $(TF_IMG) plan

tf-apply:
	$(PODMAN) run --rm $(TF_MOUNT) $(TF_IMG) apply
