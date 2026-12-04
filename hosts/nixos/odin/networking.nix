{ config, lib, ... }:

let
  lanInterface = "lan0";
  # Verified against NetworkManager's PermHwAddress on Odin's Intel I225-V.
  lanMac = "3c:7c:3f:ef:f4:dc";
in
{
  # Stage 1 also includes this link file, so naming precedes NetworkManager.
  # Deploy this rename with `nixos-rebuild boot`, then reboot from a console.
  systemd.network.links."10-odin-lan" = {
    matchConfig.PermanentMACAddress = lanMac;
    linkConfig = {
      NamePolicy = "";
      Name = lanInterface;
    };
  };

  # The LAN SSH rules and VM NAT share this interface definition.
  networking.nat.externalInterface = lanInterface;

  networking.networkmanager = {
    logLevel = "INFO";
    # Avoid an automatically generated profile racing the declarative one.
    settings.main.no-auto-default = lanMac;
    ensureProfiles.profiles.odin-lan = {
      connection = {
        id = "odin-lan";
        uuid = "c7e6ea8c-2db5-4fd9-8640-7a53d4de0f57";
        type = "ethernet";
        autoconnect = true;
        autoconnect-priority = 100;
        # Zero means unlimited retries, without the default batch cooldown.
        autoconnect-retries = 0;
      };
      ethernet = {
        # Match the hardware rather than its name, including during migration.
        mac-address = lanMac;
        cloned-mac-address = "permanent";
      };
      ipv4 = {
        method = "auto";
        dhcp-client-id = "mac";
        dhcp-timeout = 45;
        may-fail = true;
      };
      ipv6 = {
        method = "auto";
        may-fail = true;
      };
    };
  };

  # Preserve network evidence independently of high-volume container logs.
  # Read with `journalctl --namespace=network`; use --namespace='*' to merge
  # it with the main journal (kernel messages and service lifecycle events).
  environment.etc."systemd/journald@network.conf".text = ''
    [Journal]
    Storage=persistent
    SystemMaxUse=512M
    SystemMaxFileSize=32M
    MaxRetentionSec=30day
    SyncIntervalSec=30s
  '';

  # Keep early-boot services (resolved/timesyncd) in the default journal:
  # namespaced logging would introduce a dependency on sysinit.target.
  systemd.services = lib.genAttrs [
    "NetworkManager"
    "NetworkManager-wait-online"
    "tailscaled"
  ] (_: {
    serviceConfig.LogNamespace = "network";
  }) // {
    "systemd-journald@".restartTriggers = [
      config.environment.etc."systemd/journald@network.conf".source
    ];
  };
}
