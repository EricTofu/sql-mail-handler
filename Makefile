IMAGE  := sql-mail-handler-dev
PODMAN := podman
MOUNT  := -v $(PWD):/app:Z -w /app
TF_IMG := docker.io/hashicorp/terraform:latest

.PHONY: image test build tf-init tf-plan tf-apply

image:
	$(PODMAN) build -t $(IMAGE) -f Containerfile .

test: image
	$(PODMAN) run --rm $(MOUNT) $(IMAGE) pytest -v

build: image
	$(PODMAN) run --rm $(MOUNT) $(IMAGE) sh scripts/build_zip.sh

tf-init:
	$(PODMAN) run --rm $(MOUNT)/infra $(TF_IMG) init

tf-plan:
	$(PODMAN) run --rm $(MOUNT)/infra $(TF_IMG) plan

tf-apply:
	$(PODMAN) run --rm $(MOUNT)/infra $(TF_IMG) apply
