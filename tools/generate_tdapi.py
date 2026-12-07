#!/usr/bin/env python3
"""
Generate Kotlin Multiplatform TdApi.kt (kotlinx.serialization) directly from TDLib's td_api.tl.

Usage:
    python3 tools/generate_tdapi.py <input_td_api.tl> <output_TdApi.kt> [--package org.drinkless.tdlib]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple


BUILTIN_CONSTRUCTORS = {
    "double",
    "string",
    "int32",
    "int53",
    "int64",
    "bytes",
    "boolFalse",
    "boolTrue",
    "vector",
}

PRIMITIVE_TL_TYPES = {
    "Bool",
    "int32",
    "int53",
    "int64",
    "double",
    "string",
    "bytes",
}

KOTLIN_HARD_KEYWORDS = {
    "as", "break", "class", "continue", "do", "else", "false", "for", "fun",
    "if", "in", "interface", "is", "null", "object", "package", "return",
    "super", "this", "throw", "true", "try", "typealias", "typeof", "val",
    "var", "when", "while",
}

NULLABLE_PATTERNS = (
    "may be null",
    "pass null",
    "if null",
    "or null",
)


@dataclass
class TlField:
    name: str
    tl_type: str
    doc: str = ""
    nullable: bool = False


@dataclass
class TlEntry:
    ctor_name: str
    result_type: str
    fields: List[TlField] = field(default_factory=list)
    description: str = ""
    is_function: bool = False


def to_pascal_case(name: str) -> str:
    if not name:
        return name
    parts = [p for p in name.split("_") if p]
    if len(parts) == 1:
        return parts[0][0].upper() + parts[0][1:]
    return "".join(p[0].upper() + p[1:] for p in parts)


def to_camel_case(name: str) -> str:
    if not name:
        return name
    parts = [p for p in name.split("_") if p]
    if not parts:
        return name
    first = parts[0][0].lower() + parts[0][1:]
    rest = "".join(p[0].upper() + p[1:] for p in parts[1:])
    return first + rest


def escape_kotlin_ident(ident: str) -> str:
    if ident in KOTLIN_HARD_KEYWORDS:
        return f"`{ident}`"
    return ident


def sanitize_kdoc(text: str) -> str:
    text = " ".join(text.split())
    text = text.replace("/*", "/ *").replace("*/", "* /")
    return text.strip()


def split_vector(tl_type: str) -> Optional[str]:
    tl_type = tl_type.strip()
    if tl_type.startswith("vector<") and tl_type.endswith(">"):
        return tl_type[7:-1].strip()
    return None


def is_object_tl_type(tl_type: str) -> bool:
    tl_type = tl_type.strip()
    if tl_type in PRIMITIVE_TL_TYPES:
        return False
    if split_vector(tl_type) is not None:
        return False
    return True


def is_nullable_doc(doc: str) -> bool:
    lower = doc.lower()
    return any(pat in lower for pat in NULLABLE_PATTERNS)


def parse_tl_file(tl_path: Path) -> Tuple[Dict[str, str], List[TlEntry], List[TlEntry], List[str]]:
    """
    Returns:
      class_docs: {ClassName -> description}
      objects: list of object constructors
      functions: list of function constructors
      warnings: list of non-fatal parser warnings
    """
    class_docs: Dict[str, str] = {}
    objects: List[TlEntry] = []
    functions: List[TlEntry] = []
    warnings: List[str] = []

    in_functions = False
    current_class: Optional[str] = None
    pending_docs: Dict[str, str] = {}
    last_tag: Optional[str] = None
    last_target: Optional[str] = None  # "class" or "entry"
    stmt_lines: List[str] = []

    def append_doc(target: str, tag: str, text: str) -> None:
        if not text:
            return
        if target == "class" and current_class:
            prev = class_docs.get(current_class, "")
            class_docs[current_class] = f"{prev} {text}".strip()
        elif target == "entry":
            prev = pending_docs.get(tag, "")
            pending_docs[tag] = f"{prev} {text}".strip()

    lines = tl_path.read_text(encoding="utf-8").splitlines()
    for line_no, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line:
            continue

        if line == "---functions---":
            in_functions = True
            pending_docs.clear()
            current_class = None
            last_tag = None
            last_target = None
            stmt_lines.clear()
            continue

        if line == "---types---":
            in_functions = False
            pending_docs.clear()
            current_class = None
            last_tag = None
            last_target = None
            stmt_lines.clear()
            continue

        if line.startswith("//-"):
            cont = line[3:].strip()
            if last_target and last_tag:
                append_doc(last_target, last_tag, cont)
            continue

        if line.startswith("//@"):
            body = line[2:].strip()
            # Split into @tag value pairs (multiple tags can appear on one line)
            matches = list(re.finditer(r"@([a-zA-Z0-9_]+)\s*", body))
            for idx, m in enumerate(matches):
                tag = m.group(1)
                start = m.end()
                end = matches[idx + 1].start() if idx + 1 < len(matches) else len(body)
                val = body[start:end].strip()
                if tag == "class":
                    current_class = val.split()[0] if val else None
                    pending_docs.clear()
                    last_tag = "class"
                    last_target = "class"
                elif tag == "description" and last_target == "class" and current_class and idx > 0:
                    # //@class Foo @description Bar
                    class_docs[current_class] = val
                    last_tag = "description"
                    last_target = "class"
                else:
                    current_class = None
                    pending_docs[tag] = val
                    last_tag = tag
                    last_target = "entry"
            continue

        if line.startswith("//"):
            continue

        stmt_lines.append(line)
        if not line.endswith(";"):
            continue

        stmt = " ".join(stmt_lines).rstrip(";").strip()
        stmt_lines.clear()
        current_class = None
        last_tag = None
        last_target = None

        if not stmt:
            continue

        # Skip TL built-in declarations (e.g. double ? = Double;, vector {t:Type} # [ t ] = Vector t;)
        if "=" not in stmt:
            warnings.append(f"Line {line_no}: statement without '=' skipped: {stmt}")
            pending_docs.clear()
            continue

        lhs, rhs = stmt.split("=", 1)
        lhs_tokens = lhs.strip().split()
        result_type = rhs.strip()

        if not lhs_tokens or not result_type:
            warnings.append(f"Line {line_no}: malformed statement skipped: {stmt}")
            pending_docs.clear()
            continue

        ctor_name = lhs_tokens[0]
        if (
            ctor_name in BUILTIN_CONSTRUCTORS
            or "?" in lhs_tokens
            or any("{" in t or "[" in t or "#" in t for t in lhs_tokens)
        ):
            pending_docs.clear()
            continue

        fields: List[TlField] = []
        for token in lhs_tokens[1:]:
            if ":" not in token:
                warnings.append(f"Line {line_no}: unexpected field token '{token}' in '{ctor_name}'")
                continue
            fname, ftype = token.split(":", 1)
            fdoc = pending_docs.get(fname) or pending_docs.get(f"param_{fname}") or ""
            nullable = is_object_tl_type(ftype) and is_nullable_doc(fdoc)
            fields.append(TlField(name=fname, tl_type=ftype, doc=fdoc, nullable=nullable))

        entry = TlEntry(
            ctor_name=ctor_name,
            result_type=result_type,
            fields=fields,
            description=pending_docs.get("description", ""),
            is_function=in_functions,
        )
        pending_docs.clear()

        if in_functions:
            functions.append(entry)
        else:
            objects.append(entry)

    if stmt_lines:
        warnings.append(f"Unclosed trailing statement at EOF: {' '.join(stmt_lines)}")

    return class_docs, objects, functions, warnings


def resolve_kotlin_type(
    tl_type: str,
    known_types: Dict[str, str],
    warnings: List[str],
    nullable: bool = False,
) -> Tuple[str, Optional[str]]:
    """
    Returns (kotlin_type_string, default_value_expression_or_None).
    """
    tl_type = tl_type.strip()
    inner_vec = split_vector(tl_type)
    if inner_vec is not None:
        inner_kt, _ = resolve_kotlin_type(inner_vec, known_types, warnings, nullable=False)
        return f"List<{inner_kt}>", "emptyList()"

    if tl_type == "Bool":
        return "Boolean", "false"
    if tl_type == "int32":
        return "Int", "0"
    if tl_type == "int53":
        return "Long", "0L"
    if tl_type == "int64":
        return "TdInt64", "0L"
    if tl_type == "double":
        return "Double", "0.0"
    if tl_type == "string":
        return "String", '""'
    if tl_type == "bytes":
        return "TdBytes", "ByteArray(0)"

    pascal = to_pascal_case(tl_type)
    kt_name = known_types.get(pascal.lower())
    if kt_name is None:
        warnings.append(f"Unknown TL type '{tl_type}', mapped to '{pascal}'")
        kt_name = pascal

    if nullable:
        return f"{kt_name}?", "null"
    return kt_name, None


def render_kdoc(lines: List[str], indent: str = "    ") -> List[str]:
    cleaned = [sanitize_kdoc(l) for l in lines if l and sanitize_kdoc(l)]
    if not cleaned:
        return []
    out = [f"{indent}/**"]
    for l in cleaned:
        out.append(f"{indent} * {l}")
    out.append(f"{indent} */")
    return out


def render_entry(
    entry: TlEntry,
    parent_type: str,
    known_types: Dict[str, str],
    warnings: List[str],
) -> List[str]:
    class_name = to_pascal_case(entry.ctor_name)
    out: List[str] = []

    doc_lines: List[str] = []
    if entry.description:
        doc_lines.append(entry.description)
    for f in entry.fields:
        prop_name = to_camel_case(f.name)
        fdoc = sanitize_kdoc(f.doc) if f.doc else ""
        if fdoc:
            doc_lines.append(f"@property {prop_name} {fdoc}")
    out.extend(render_kdoc(doc_lines, indent="    "))

    out.append("    @Serializable")
    out.append(f'    @SerialName("{entry.ctor_name}")')

    if not entry.fields:
        out.append(f"    data object {class_name} : {parent_type}")
        return out

    out.append(f"    data class {class_name}(")
    for idx, f in enumerate(entry.fields):
        kt_type, default_val = resolve_kotlin_type(
            f.tl_type, known_types, warnings, nullable=f.nullable
        )
        prop_name = escape_kotlin_ident(to_camel_case(f.name))
        comma = "," if idx < len(entry.fields) - 1 else ""
        default_part = f" = {default_val}" if default_val is not None else ""
        out.append(f'        @SerialName("{f.name}") val {prop_name}: {kt_type}{default_part}{comma}')
    out.append(f"    ) : {parent_type}")
    return out


def generate_kotlin(
    tl_path: Path,
    package_name: str,
    strict: bool = False,
) -> Tuple[str, Dict[str, object]]:
    class_docs, objects, functions, warnings = parse_tl_file(tl_path)

    # Group object constructors by their ResultType
    by_result_type: Dict[str, List[TlEntry]] = defaultdict(list)
    for obj in objects:
        by_result_type[to_pascal_case(obj.result_type)].append(obj)

    # Build symbol table of all generated Kotlin object/interface names
    known_types: Dict[str, str] = {}
    sealed_bases: Dict[str, str] = {}  # base_pascal -> base_pascal

    for result_type, entries in by_result_type.items():
        if len(entries) == 1 and to_pascal_case(entries[0].ctor_name) == result_type:
            known_types[result_type.lower()] = result_type
        else:
            sealed_bases[result_type] = result_type
            known_types[result_type.lower()] = result_type
            for e in entries:
                cname = to_pascal_case(e.ctor_name)
                known_types[cname.lower()] = cname

    # Collision check
    seen_decl_names: Dict[str, str] = {}
    for base in sealed_bases:
        if base in seen_decl_names:
            warnings.append(f"Duplicate declaration name: {base}")
        seen_decl_names[base] = "sealed interface"
    for obj in objects:
        cname = to_pascal_case(obj.ctor_name)
        if cname in seen_decl_names:
            warnings.append(f"Duplicate declaration name: {cname}")
        seen_decl_names[cname] = "object"
    for fn in functions:
        fname = to_pascal_case(fn.ctor_name)
        if fname in seen_decl_names:
            warnings.append(f"Duplicate declaration name: {fname}")
        seen_decl_names[fname] = "function"

    lines: List[str] = [
        "// Auto-generated from td_api.tl by tools/generate_tdapi.py. DO NOT EDIT.",
        '@file:Suppress("ArrayInDataClass", "unused", "RedundantVisibilityModifier")',
        "",
        f"package {package_name}",
        "",
        "import kotlinx.serialization.KSerializer",
        "import kotlinx.serialization.SerialName",
        "import kotlinx.serialization.Serializable",
        "import kotlinx.serialization.descriptors.PrimitiveKind",
        "import kotlinx.serialization.descriptors.PrimitiveSerialDescriptor",
        "import kotlinx.serialization.descriptors.SerialDescriptor",
        "import kotlinx.serialization.encoding.Decoder",
        "import kotlinx.serialization.encoding.Encoder",
        "import kotlinx.serialization.json.Json",
        "import kotlinx.serialization.json.JsonDecoder",
        "import kotlinx.serialization.json.JsonElement",
        "import kotlinx.serialization.json.JsonObject",
        "import kotlinx.serialization.json.JsonPrimitive",
        "import kotlinx.serialization.json.buildJsonObject",
        "import kotlinx.serialization.json.contentOrNull",
        "import kotlinx.serialization.json.jsonPrimitive",
        "import kotlinx.serialization.json.longOrNull",
        "import kotlinx.serialization.json.put",
        "",
        "typealias TdInt64 = @Serializable(with = TdInt64Serializer::class) Long",
        "typealias TdBytes = @Serializable(with = TdBytesSerializer::class) ByteArray",
        "",
        "object TdInt64Serializer : KSerializer<Long> {",
        '    override val descriptor: SerialDescriptor = PrimitiveSerialDescriptor("TdInt64", PrimitiveKind.STRING)',
        "",
        "    override fun serialize(encoder: Encoder, value: Long) {",
        "        encoder.encodeString(value.toString())",
        "    }",
        "",
        "    override fun deserialize(decoder: Decoder): Long {",
        "        if (decoder is JsonDecoder) {",
        "            val primitive = decoder.decodeJsonElement().jsonPrimitive",
        "            return primitive.longOrNull ?: primitive.content.toLong()",
        "        }",
        "        return decoder.decodeString().toLong()",
        "    }",
        "}",
        "",
        "object TdBytesSerializer : KSerializer<ByteArray> {",
        '    private const val ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"',
        "    private val DECODE_TABLE = IntArray(128) { -1 }.apply {",
        "        for (i in ALPHABET.indices) this[ALPHABET[i].code] = i",
        "    }",
        "",
        '    override val descriptor: SerialDescriptor = PrimitiveSerialDescriptor("TdBytes", PrimitiveKind.STRING)',
        "",
        "    override fun serialize(encoder: Encoder, value: ByteArray) {",
        "        encoder.encodeString(encodeBase64(value))",
        "    }",
        "",
        "    override fun deserialize(decoder: Decoder): ByteArray {",
        "        return decodeBase64(decoder.decodeString())",
        "    }",
        "",
        "    private fun encodeBase64(bytes: ByteArray): String {",
        '        if (bytes.isEmpty()) return ""',
        "        val sb = StringBuilder(((bytes.size + 2) / 3) * 4)",
        "        var i = 0",
        "        while (i < bytes.size) {",
        "            val b0 = bytes[i++].toInt() and 0xFF",
        "            val hasB1 = i < bytes.size",
        "            val b1 = if (hasB1) bytes[i++].toInt() and 0xFF else 0",
        "            val hasB2 = i < bytes.size",
        "            val b2 = if (hasB2) bytes[i++].toInt() and 0xFF else 0",
        "",
        "            val triple = (b0 shl 16) or (b1 shl 8) or b2",
        "            sb.append(ALPHABET[(triple ushr 18) and 0x3F])",
        "            sb.append(ALPHABET[(triple ushr 12) and 0x3F])",
        "            sb.append(if (hasB1) ALPHABET[(triple ushr 6) and 0x3F] else '=')",
        "            sb.append(if (hasB2) ALPHABET[triple and 0x3F] else '=')",
        "        }",
        "        return sb.toString()",
        "    }",
        "",
        "    private fun decodeBase64(input: String): ByteArray {",
        "        if (input.isEmpty()) return ByteArray(0)",
        "        val out = ArrayList<Byte>((input.length * 3) / 4)",
        "        var buf = 0",
        "        var bits = 0",
        "        for (ch in input) {",
        "            if (ch == '=') break",
        "            val code = ch.code",
        "            if (code >= 128) continue",
        "            val v = DECODE_TABLE[code]",
        "            if (v < 0) continue",
        "            buf = (buf shl 6) or v",
        "            bits += 6",
        "            if (bits >= 8) {",
        "                bits -= 8",
        "                out.add(((buf ushr bits) and 0xFF).toByte())",
        "            }",
        "        }",
        "        return out.toByteArray()",
        "    }",
        "}",
        "",
        "object TdApi {",
        "    sealed interface TdObject",
        "",
        "    sealed interface TdFunction<out R : TdObject>",
        "",
    ]

    # Emit sealed base interfaces + objects
    for result_type, entries in by_result_type.items():
        if result_type in sealed_bases:
            doc = class_docs.get(result_type, "")
            lines.extend(render_kdoc([doc] if doc else [], indent="    "))
            lines.append("    @Serializable")
            lines.append(f"    sealed interface {result_type} : TdObject")
            lines.append("")
            parent_type = result_type
        else:
            parent_type = "TdObject"

        for entry in entries:
            lines.extend(render_entry(entry, parent_type, known_types, warnings))
            lines.append("")

    # Emit functions
    for fn in functions:
        ret_type, _ = resolve_kotlin_type(fn.result_type, known_types, warnings, nullable=False)
        lines.extend(render_entry(fn, f"TdFunction<{ret_type}>", known_types, warnings))
        lines.append("")

    # Emit encodeFunctionToJson (grouped by first char of class name if large, or direct exhaustive when)
    lines.extend([
        "    fun encodeFunctionToJson(",
        "        json: Json,",
        "        function: TdFunction<*>,",
        "        extra: String? = null,",
        "    ): String {",
        "        val (typeName, element) = encodeFunctionElement(json, function)",
        "        val obj = element as JsonObject",
        "        return buildJsonObject {",
        '            put("@type", JsonPrimitive(typeName))',
        '            if (extra != null) put("@extra", JsonPrimitive(extra))',
        "            for ((k, v) in obj) {",
        '                if (k != "@type" && k != "@extra") put(k, v)',
        "            }",
        "        }.toString()",
        "    }",
        "",
        "    private fun encodeFunctionElement(",
        "        json: Json,",
        "        function: TdFunction<*>,",
        "    ): Pair<String, JsonElement> = when (function) {",
    ])
    for fn in functions:
        fname = to_pascal_case(fn.ctor_name)
        lines.append(
            f'        is {fname} -> "{fn.ctor_name}" to json.encodeToJsonElement({fname}.serializer(), function)'
        )
    lines.extend([
        "    }",
        "",
        "    fun decodeTdObject(json: Json, obj: JsonObject): TdObject {",
        '        val typeName = obj["@type"]?.jsonPrimitive?.contentOrNull',
        '            ?: throw IllegalArgumentException("Missing @type in TDLib JSON object: $obj")',
        "        return decodeByType(json, typeName, obj)",
        "    }",
        "",
    ])

    # Group decodeByType by first character to stay well below JVM 64KB method bytecode limit
    buckets: Dict[str, List[TlEntry]] = defaultdict(list)
    for obj in objects:
        first_ch = obj.ctor_name[0].lower() if obj.ctor_name else "_"
        bucket_key = first_ch if "a" <= first_ch <= "z" else "other"
        buckets[bucket_key].append(obj)

    lines.append("    private fun decodeByType(json: Json, typeName: String, obj: JsonObject): TdObject {")
    lines.append("        val key = typeName.firstOrNull()?.lowercaseChar()")
    lines.append("        val result = when (key) {")
    for bkey in sorted(buckets.keys()):
        if bkey == "other":
            continue
        lines.append(f"            '{bkey}' -> decodeBucket_{bkey}(json, typeName, obj)")
    if "other" in buckets:
        lines.append("            else -> decodeBucket_other(json, typeName, obj)")
    else:
        lines.append("            else -> null")
    lines.extend([
        "        }",
        '        return result ?: throw IllegalArgumentException("Unknown TDLib @type: $typeName")',
        "    }",
        "",
    ])

    for bkey in sorted(buckets.keys()):
        lines.append(
            f"    private fun decodeBucket_{bkey}(json: Json, typeName: String, obj: JsonObject): TdObject? = when (typeName) {{"
        )
        for obj in buckets[bkey]:
            cname = to_pascal_case(obj.ctor_name)
            lines.append(f'        "{obj.ctor_name}" -> json.decodeFromJsonElement({cname}.serializer(), obj)')
        lines.append("        else -> null")
        lines.append("    }")
        lines.append("")

    lines.append("}")
    lines.append("")

    stats: Dict[str, object] = {
        "source": tl_path.name,
        "package": package_name,
        "sealed_interfaces": len(sealed_bases),
        "objects": len(objects),
        "functions": len(functions),
        "warnings_count": len(warnings),
        "warnings": warnings[:50],
    }

    if strict and warnings:
        raise RuntimeError(
            f"Strict mode failed with {len(warnings)} warning(s):\n" + "\n".join(warnings[:20])
        )

    return "\n".join(lines), stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate TdApi.kt from TDLib td_api.tl")
    parser.add_argument("input_tl", help="Path to td_api.tl")
    parser.add_argument("output_kt", help="Path to output TdApi.kt")
    parser.add_argument(
        "--package",
        default=os.environ.get("TDAPI_PACKAGE", "org.drinkless.tdlib"),
        help="Kotlin package name (default: org.drinkless.tdlib)",
    )
    args = parser.parse_args()

    strict = os.environ.get("GENERATOR_STRICT", "0") == "1"
    input_path = Path(args.input_tl)
    output_path = Path(args.output_kt)

    if not input_path.is_file():
        print(f"Error: input file not found: {input_path}", file=sys.stderr)
        return 1

    try:
        kotlin_src, stats = generate_kotlin(input_path, args.package, strict=strict)
    except Exception as exc:
        print(f"Generation failed: {exc}", file=sys.stderr)
        return 1

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(kotlin_src, encoding="utf-8")

    stats_path = output_path.with_suffix(".generation-stats.json")
    stats_path.write_text(json.dumps(stats, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(
        f"Generated {output_path} "
        f"(sealed={stats['sealed_interfaces']}, objects={stats['objects']}, "
        f"functions={stats['functions']}, warnings={stats['warnings_count']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())