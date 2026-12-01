{
  autoPatchelfHook,
  fetchurl,
  lib,
  makeBinaryWrapper,
  stdenvNoCC,
}:

let
  manifest = lib.importJSON ./manifest.json;
in
stdenvNoCC.mkDerivation (finalAttrs: {
  pname = "antigravity-cli";
  inherit (manifest) version;

  src = fetchurl {
    url = manifest.url;
    hash = builtins.convertHash {
      hash = manifest.sha512;
      hashAlgo = "sha512";
      toHashFormat = "sri";
    };
  };

  sourceRoot = ".";

  nativeBuildInputs = [
    autoPatchelfHook
    makeBinaryWrapper
  ];

  dontBuild = true;
  dontStrip = true;

  installPhase = ''
    runHook preInstall

    install -Dm755 antigravity $out/libexec/antigravity-cli/agy
    makeBinaryWrapper $out/libexec/antigravity-cli/agy $out/bin/agy \
      --set AGY_CLI_DISABLE_AUTO_UPDATE true

    runHook postInstall
  '';

  doInstallCheck = true;
  installCheckPhase = ''
    runHook preInstallCheck

    tmp_home="$(mktemp -d)"
    actual_version="$(HOME="$tmp_home" $out/bin/agy --version)"
    rm -rf "$tmp_home"

    if [[ "$actual_version" != *"${finalAttrs.version}"* ]]; then
      echo "Built Antigravity CLI reported $actual_version, expected ${finalAttrs.version}." >&2
      exit 1
    fi

    runHook postInstallCheck
  '';

  meta = {
    description = "Google Antigravity coding agent for the terminal";
    homepage = "https://antigravity.google/docs/cli/getting-started";
    downloadPage = "https://antigravity.google/download";
    license = lib.licenses.unfree;
    mainProgram = "agy";
    sourceProvenance = with lib.sourceTypes; [ binaryNativeCode ];
    platforms = [ "x86_64-linux" ];
  };
})
