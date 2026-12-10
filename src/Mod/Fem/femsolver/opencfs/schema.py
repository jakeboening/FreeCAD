# SPDX-License-Identifier: LGPL-2.1-or-later
"""Context-sensitive element and attribute choices from the bundled openCFS schemas."""

from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from lxml import etree as ET

RESOURCES = Path(__file__).with_name("resources")
ENTRIES = {
    "Simulation": "CFS-Simulation/CFS.xsd",
    "Material": "CFS-Material/CFS_Material.xsd",
    "CFSdat": "CFS-Dat/CFS_Dat.xsd",
}
XS = "{http://www.w3.org/2001/XMLSchema}"


def parse(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    parser = ET.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)
    root = ET.fromstring(data, parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError("openCFS input must not contain a document type declaration")
    return root


def serialize(root):
    return ET.tostring(root.getroottree(), encoding="UTF-8", xml_declaration=True).decode()


def local(node):
    return ET.QName(node).localname


class Schema:
    def __init__(self, kind):
        entry = RESOURCES / ENTRIES[kind]
        self.globals = {}
        self.sources = set()
        self.substitutes = defaultdict(list)
        self._read(entry)
        for (kind, _), decl in self.globals.items():
            if kind == "element" and "substitutionGroup" in decl.attrib:
                self.substitutes[self.qname(decl, "substitutionGroup")].append(decl)
        self.validator = ET.XMLSchema(ET.parse(str(entry)))

    def _read(self, path):
        path = path.resolve()
        if path in self.sources:
            return
        self.sources.add(path)
        root = ET.parse(str(path)).getroot()
        for item in root:
            if item.tag in (XS + "include", XS + "import"):
                self._read(path.parent / item.attrib["schemaLocation"])
            elif isinstance(item.tag, str) and item.get("name"):
                self.globals[local(item), self.name(item)] = item

    @staticmethod
    def name(decl):
        namespace = decl.getroottree().getroot().get("targetNamespace")
        return str(ET.QName(namespace, decl.attrib["name"]))

    @staticmethod
    def qname(node, key):
        value = node.get(key)
        if not value:
            return None
        prefix, _, name = value.rpartition(":")
        return str(ET.QName(node.nsmap.get(prefix or None), name))

    def resolve(self, node, kind):
        return self.globals.get((kind, self.qname(node, "ref")), node)

    def _type(self, decl):
        for child in decl:
            if child.tag in (XS + "complexType", XS + "simpleType"):
                return child
        name = self.qname(decl, "type")
        return self.globals.get(("complexType", name), self.globals.get(("simpleType", name)))

    @lru_cache(maxsize=8192)
    def members(self, decl, kind):
        """Direct children or attributes including named groups and inherited declarations."""
        found = {}

        def visit(node, seen):
            if node is None or node in seen:
                return
            seen = seen | {node}
            if node.tag in (XS + "extension", XS + "restriction"):
                visit(self.globals.get(("complexType", self.qname(node, "base"))), seen)
            for child in node:
                if child.tag == XS + kind:
                    target = self.resolve(child, kind)
                    if child.get("use") == "prohibited":
                        found.pop(target.get("name"), None)
                        continue
                    choices = [target]
                    while choices:
                        option = choices.pop()
                        if option.get("abstract") not in ("true", "1"):
                            found[option.attrib["name"]] = option
                        if kind == "element" and "ref" in child.attrib:
                            choices.extend(reversed(self.substitutes.get(self.name(option), ())))
                elif child.tag in (XS + "group", XS + "attributeGroup"):
                    visit(self.resolve(child, local(child)), seen)
                elif child.tag in {
                    XS + tag
                    for tag in (
                        "sequence",
                        "choice",
                        "all",
                        "complexContent",
                        "simpleContent",
                        "extension",
                        "restriction",
                    )
                }:
                    visit(child, seen)

        if decl is not None:
            visit(self._type(decl), set())
        return found

    def declaration(self, node):
        path = list(node.iterancestors())[::-1] + [node]
        decl = self.globals.get(("element", path[0].tag))
        for part in path[1:]:
            decl = self.members(decl, "element").get(local(part))
        return decl

    def values(self, decl):
        choices = []
        typ = self._type(decl) if decl is not None else None
        while typ is not None:
            restriction = typ.find(XS + "restriction")
            if restriction is None:
                break
            choices.extend(e.get("value") for e in restriction.findall(XS + "enumeration"))
            typ = self.globals.get(("simpleType", self.qname(restriction, "base")))
        return choices

    def validate(self, root):
        self.validator.assertValid(root)


@lru_cache(maxsize=len(ENTRIES))
def get(kind):
    return Schema(kind)
