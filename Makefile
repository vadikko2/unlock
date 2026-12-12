.PHONY: add-client list-clients export-client build-client-routing help

help:
	@echo 'make add-client NAME="Device"      — new peer + clients/Device.conf'
	@echo 'make export-client NAME="Device"   — rebuild clients/Device.conf'
	@echo 'make list-clients'
	@echo 'make build-client-routing          — compile amnezia/client-routing.yaml'
	@echo 'Then: git add amnezia/wireguard/wg0.json && git commit && git push'

add-client:
ifndef NAME
	$(error Usage: make add-client NAME="Device name")
endif
	./scripts/add-amnezia-client.py "$(NAME)"

list-clients:
	./scripts/export-amnezia-client.py --list

export-client:
ifndef NAME
	$(error Usage: make export-client NAME="Device name")
endif
	./scripts/export-amnezia-client.py "$(NAME)"

build-client-routing:
	python3 scripts/build-client-routing.py
