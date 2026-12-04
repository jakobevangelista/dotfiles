{ config, lib, ... }:

{
  services.rex.enable = true;
  programs.rex.config = ../../.config/rex/init.lua;

  # Keep the Rex terminfo fallback ahead of any host-specific SSH rules.
  programs.ssh = {
    enable = true;
    enableDefaultConfig = false;
  };

  # Rex's SSH transport also checks this path when a non-interactive shell
  # does not expose the Home Manager package profile.
  home.file.".local/bin/rex".source = lib.getExe config.programs.rex.package;
}
