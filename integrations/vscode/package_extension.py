"""Build a local VSIX with Python's standard library; no npm downloads needed."""
from pathlib import Path
from xml.etree import ElementTree as ET
import hashlib
import json
import zipfile


def build() -> Path:
    source = Path(__file__).resolve().parent
    repo = source.parent.parent
    package = json.loads((source / "package.json").read_text(encoding="utf-8"))
    ns = "http://schemas.microsoft.com/developer/vsx-schema/2011"
    ET.register_namespace("", ns)
    def element(parent, tag, attrs=None, text=None):
        node = ET.SubElement(parent, f"{{{ns}}}{tag}", attrs or {})
        node.text = text
        return node
    manifest = ET.Element(f"{{{ns}}}PackageManifest", {"Version": "2.0.0"})
    metadata = element(manifest, "Metadata")
    element(metadata, "Identity", {"Language": "en-US", "Id": package["name"], "Version": package["version"], "Publisher": package["publisher"]})
    element(metadata, "DisplayName", text=package["displayName"])
    element(metadata, "Description", {"{http://www.w3.org/XML/1998/namespace}space": "preserve"}, package["description"])
    element(metadata, "Categories", text="Other")
    element(metadata, "License", text="extension/LICENSE")
    properties = element(metadata, "Properties")
    for key, value in {"Engine": package["engines"]["vscode"], "ExtensionKind": "workspace", "PreRelease": "false"}.items():
        element(properties, "Property", {"Id": f"Microsoft.VisualStudio.Code.{key}", "Value": value})
    installation = element(manifest, "Installation")
    element(installation, "InstallationTarget", {"Id": "Microsoft.VisualStudio.Code"})
    element(manifest, "Dependencies")
    assets = element(manifest, "Assets")
    for kind, file in {"Microsoft.VisualStudio.Code.Manifest": "package.json", "Microsoft.VisualStudio.Services.Content.Details": "README.md", "Microsoft.VisualStudio.Services.Content.License": "LICENSE"}.items():
        element(assets, "Asset", {"Type": kind, "Path": "extension/" + file, "Addressable": "true"})
    types = ET.Element("Types", {"xmlns": "http://schemas.openxmlformats.org/package/2006/content-types"})
    for extension, content_type in {"json": "application/json", "js": "application/javascript", "md": "text/markdown", "vsixmanifest": "text/xml"}.items():
        ET.SubElement(types, "Default", {"Extension": extension, "ContentType": content_type})
    ET.SubElement(types, "Override", {"PartName": "/extension/LICENSE", "ContentType": "text/plain"})
    destination = repo / "output" / "ide" / f"{package['name']}-{package['version']}.vsix"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", ET.tostring(types, encoding="utf-8", xml_declaration=True))
        archive.writestr("extension.vsixmanifest", ET.tostring(manifest, encoding="utf-8", xml_declaration=True))
        for file in ("package.json", "extension.js", "bridge.js", "README.md"):
            archive.write(source / file, "extension/" + file)
        archive.write(repo / "LICENSE", "extension/LICENSE")
    with zipfile.ZipFile(destination) as archive:
        assert archive.testzip() is None
    print(destination)
    print("sha256=" + hashlib.sha256(destination.read_bytes()).hexdigest())
    return destination


if __name__ == "__main__":
    build()
