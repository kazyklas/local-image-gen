# NixOS

This is how to run image-gen on NixOS: ComfyUI as a Podman container started by
`virtualisation.oci-containers` (GPU through CDI), the image-gen app as a second container
next to it.

> **Status:** the snippet below was checked to be valid Nix syntax (`nix-instantiate --parse`).
> It was **not** built or activated with `nixos-rebuild`. The ComfyUI half is a reduced copy of a
> module that does run on a NixOS host. Treat the app container as untested and report problems.

## What you need

* NVIDIA driver and the container toolkit with CDI:
  `hardware.nvidia-container-toolkit.enable = true;` and `virtualisation.podman.enable = true;`
* The app image. Until a published image exists, build it from a checkout:
  `podman build --target runtime -t image-gen:local .` (as root if the unit runs as root).
* The model files in `/srv/image-gen/comfy/models` (run `make models` once, or point
  `COMFY_DATA_DIR` at an existing ComfyUI data directory such as `/srv/video-studio`).

## Module sketch

```nix
{ config, lib, pkgs, ... }:
let
  uid = config.users.users.myuser.uid;            # owner of the data folders
  gid = config.users.groups.users.gid;
  comfyDir = "/srv/image-gen/comfy";
  dataDir = "/srv/image-gen/data";
  comfyImage = "docker.io/yanwk/comfyui-boot:cu130-slim-v2@sha256:ad3e5eb6b791a93a5f62d5ce8007ee02fb1ecfbab9b758d4da0f6e95809f5a9d";
in
{
  virtualisation.podman.enable = true;
  virtualisation.oci-containers.backend = "podman";
  hardware.nvidia-container-toolkit.enable = true;   # generates the CDI spec

  # Folders ComfyUI and the app write to, owned by your user so you can edit them by hand.
  systemd.tmpfiles.rules =
    map (d: "d ${d} 0775 ${toString uid} ${toString gid} - -") [
      comfyDir "${comfyDir}/models" "${comfyDir}/input" "${comfyDir}/output"
      "${comfyDir}/custom_nodes" "${comfyDir}/user" "${comfyDir}/cache" "${comfyDir}/config"
      "${comfyDir}/local" "${comfyDir}/user-scripts" dataDir
    ];

  virtualisation.oci-containers.containers.image-gen-comfyui = {
    image = comfyImage;
    devices = [ "nvidia.com/gpu=all" ];               # CDI
    environment.CLI_ARGS = "--reserve-vram 1";        # leave 1 GB for the desktop
    volumes = [
      "${comfyDir}/models:/root/ComfyUI/models"
      "${comfyDir}/input:/root/ComfyUI/input"
      "${comfyDir}/output:/root/ComfyUI/output"
      "${comfyDir}/custom_nodes:/root/ComfyUI/custom_nodes"
      "${comfyDir}/user:/root/ComfyUI/user"
      "${comfyDir}/cache:/root/.cache"
      "${comfyDir}/config:/root/.config"
      "${comfyDir}/local:/root/.local"
      "${comfyDir}/user-scripts:/root/user-scripts"
    ];
    extraOptions = [
      "--security-opt=label=disable"
      "--shm-size=8g"
      # Map container root onto your user, so files ComfyUI writes stay yours.
      "--uidmap=0:${toString uid}:1" "--uidmap=1:200000:65535"
      "--gidmap=0:${toString gid}:1" "--gidmap=1:200000:65535"
      "--network=image-gen"
    ];
  };

  virtualisation.oci-containers.containers.image-gen = {
    image = "localhost/image-gen:local";
    ports = [ "127.0.0.1:8765:8765" ];                # localhost only
    environment = {
      COMFY_URL = "http://image-gen-comfyui:8188";
      DATA_DIR = "/data";
    };
    volumes = [ "${dataDir}:/data" ];
    user = "${toString uid}:${toString gid}";
    dependsOn = [ "image-gen-comfyui" ];
    extraOptions = [ "--network=image-gen" ];
  };

  # The shared network (containers resolve each other by name on it).
  systemd.services.init-image-gen-network = {
    wantedBy = [ "multi-user.target" ];
    before = [ "podman-image-gen.service" "podman-image-gen-comfyui.service" ];
    serviceConfig = { Type = "oneshot"; RemainAfterExit = true; };
    script = ''
      ${pkgs.podman}/bin/podman network exists image-gen \
        || ${pkgs.podman}/bin/podman network create image-gen
    '';
  };

  # Wait for the CDI spec before starting a GPU container.
  systemd.services.podman-image-gen-comfyui = {
    requires = [ "nvidia-container-toolkit-cdi-generator.service" ];
    after = [ "nvidia-container-toolkit-cdi-generator.service" ];
  };
}
```

## Models and the custom node

Use the bootstrap container once, with the same folders:
`COMFY_DATA_DIR=/srv/image-gen/comfy make models` (needs `nix shell nixpkgs#gnumake` if `make` is
not installed). It clones ComfyUI-GGUF at the pinned commit, installs the `pre-start.sh` hook that
installs the node's Python requirements on ComfyUI's first start, and downloads and verifies the
model files. Cloning in the unit's `ExecStartPre` works as well; either way the node has
to sit in `custom_nodes/` at commit `6ea2651e7df66d7585f6ffee804b20e92fb38b8a`.

## Reusing a running ComfyUI

If a ComfyUI with these models already runs on the host (for example one listening on
`127.0.0.1:8188`), skip the ComfyUI container and run the app with `external-comfyui`
(`COMPOSE_PROFILES=external-comfyui`, plus `-f compose.host-network.yaml` when ComfyUI listens on
loopback only). Do not run two ComfyUIs on one 16 GB GPU at the same time.
