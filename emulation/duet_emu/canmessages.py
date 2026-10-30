# pyright: strict
"""Decoding CAN message payloads with CANlib's own definitions.

The layouts come from the compiler, so they are always those of the firmware being tested: a generated
translation unit declares one of each message struct in CANlib's CanMessageFormats.h and is compiled
by the ARM toolchain with debug information, and the struct layouts (bit-fields included) are read
from its DWARF. Messages that carry G-code parameters (CanMessageGeneric: M308, M950, M569...) are
decoded with CANlib's parameter tables (CanMessageGenericTables.h), dumped by a small host program;
which table goes with which message type is read from RepRapFirmware's source, where each request is
built with "CanMessageGenericConstructor cons(<table>)" before being sent as its message type.

The results are cached in build/emulation/, keyed on the sources they came from."""

from __future__ import annotations

import hashlib
import importlib
import json
import re
import shutil
import struct
import subprocess
from functools import cache
from pathlib import Path
from typing import Any, cast

from .boards import BUILD, ROOT

CANLIB = ROOT / 'lib' / 'CANlib' / 'src'
RRF_SOURCE = ROOT / 'src' / 'RepRapFirmware' / 'src'
INCLUDES = [ROOT / 'lib' / 'CANlib' / 'src', ROOT / 'lib' / 'RRFLibraries' / 'src', ROOT / 'lib' / 'CoreN2G' / 'src']
CACHE = BUILD / 'emulation'

# CANlib only needs McuType.h for the MCU-specific parts of CoreN2G, which message layouts do not use
_SHIM = '// Host build of CANlib headers: message layouts do not depend on the MCU\n#pragma once\n'

Layout = dict[str, Any]


def _struct_message_types(header: str) -> dict[str, str]:
    """Struct name -> message type name, for the structs in CanMessageFormats.h that declare their type."""
    result: dict[str, str] = {}
    for match in re.finditer(r'\bstruct\s+(?:__attribute__\s*\(\(\s*packed\s*\)\)\s*)?(\w+)(?:\s+final)?\s*(?::[^{;]*)?\{', header):
        depth = 0
        start = match.end() - 1
        for i in range(start, len(header)):
            if header[i] == '{':
                depth += 1
            elif header[i] == '}':
                depth -= 1
                if depth == 0:
                    body = header[start:i]
                    # Only the struct's own declaration, not those of structs nested in it
                    own = re.search(r'static\s+constexpr\s+CanMessageType\s+messageType\s*=\s*CanMessageType::(\w+)', body)
                    if own and own.group(1) not in result.values():
                        result[match.group(1)] = own.group(1)
                    break
    return result


def _generic_tables() -> dict[str, str]:
    """Message type name -> name of the parameter table that RepRapFirmware builds it with."""
    result: dict[str, str] = {}
    candidates: dict[str, set[str]] = {}
    for source in sorted(RRF_SOURCE.rglob('*.cpp')):
        text = source.read_text(errors='replace')
        events = sorted([(m.start(), 'table', m.group(1)) for m in re.finditer(r'CanMessageGenericConstructor\s+\w+\s*\(\s*(\w+)\s*\)', text)]
                        + [(m.start(), 'send', m.group(1)) for m in re.finditer(r'SendAndGetResponse\s*\(\s*CanMessageType::(\w+)', text)])
        table: str | None = None
        for _, kind, name in events:
            if kind == 'table':
                table = name
            elif table:
                candidates.setdefault(name, set()).add(table)
    for message, tables in candidates.items():
        result[message] = sorted(tables)[0] if len(tables) == 1 else max(sorted(tables), key=len)
    return result


def _source_hash() -> str:
    digest = hashlib.sha256()
    for path in sorted([*CANLIB.glob('*.h'), *sorted(RRF_SOURCE.rglob('*.cpp'))]):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


# Building the layout database

def _compile_layouts(work: Path, structs: list[str]) -> Path:
    work.mkdir(parents=True, exist_ok=True)
    (work / 'shim').mkdir(exist_ok=True)
    (work / 'shim' / 'McuType.h').write_text(_SHIM)
    source = work / 'layouts.cpp'
    source.write_text('#include <CanMessageFormats.h>\n\n' + ''.join(f'{s} v_{s};\n' for s in structs))
    obj = work / 'layouts.o'
    compiler = shutil.which('arm-none-eabi-g++')
    if compiler is None:
        raise RuntimeError('arm-none-eabi-g++ is needed to read the CAN message layouts')
    subprocess.run([compiler, '-std=gnu++17', '-g', '-O0', '-mcpu=cortex-m4', '-mfpu=fpv4-sp-d16', '-mfloat-abi=hard', '-mthumb',
                    '-mfp16-format=ieee', '-fno-exceptions', '-fno-rtti',
                    '-c', str(source), '-o', str(obj), f'-I{work / "shim"}', *[f'-I{i}' for i in INCLUDES]],
                   check=True, capture_output=True, text=True)
    return obj


def _dump_tables(work: Path) -> dict[str, list[list[int]]]:
    header = (CANLIB / 'CanMessageGenericTables.h').read_text()
    names = re.findall(r'constexpr\s+ParamDescriptor\s+(\w+)\s*\[\s*\]', header)
    source = work / 'tables.cpp'
    lines = ['#include <CanMessageGenericTables.h>', '#include <cstdio>',
             'static void dump(const char *name, const ParamDescriptor *p, bool last) {',
             '    std::printf("\\"%s\\":[", name);',
             '    for (bool first = true; p->letter != 0; ++p, first = false) std::printf("%s[%d,%d,%d]", first ? "" : ",", p->letter, (int)p->type, (int)p->maxArrayLength);',
             '    std::printf("]%s", last ? "" : ",");', '}',
             'int main() {', '    std::printf("{");']
    lines += [f'    dump("{n}", {n}, {"true" if i == len(names) - 1 else "false"});' for i, n in enumerate(names)]
    lines += ['    std::printf("}");', '}']
    source.write_text('\n'.join(lines) + '\n')
    program = work / 'tables'
    compiler = shutil.which('g++') or shutil.which('c++')
    if compiler is None:
        raise RuntimeError('a host C++ compiler is needed to read the CAN parameter tables')
    subprocess.run([compiler, '-std=gnu++17', str(source), '-o', str(program), f'-I{work / "shim"}', *[f'-I{i}' for i in INCLUDES]],
                   check=True, capture_output=True, text=True)
    output = subprocess.run([str(program)], check=True, capture_output=True, text=True).stdout
    return cast(dict[str, list[list[int]]], json.loads(output))


def _type_layout(die: Any, seen: dict[int, Layout]) -> Layout:
    """A JSON description of a DWARF type (a pyelftools DIE)."""
    tag = die.tag
    if tag in ('DW_TAG_typedef', 'DW_TAG_const_type', 'DW_TAG_volatile_type'):
        return _type_layout(die.get_DIE_from_attribute('DW_AT_type'), seen)
    if tag == 'DW_TAG_base_type':
        encoding = die.attributes['DW_AT_encoding'].value
        kind = {4: 'float', 5: 'int', 6: 'int', 2: 'bool'}.get(encoding, 'uint')
        return {'kind': kind, 'size': die.attributes['DW_AT_byte_size'].value, 'name': die.attributes['DW_AT_name'].value.decode()}
    if tag == 'DW_TAG_enumeration_type':
        return {'kind': 'uint', 'size': die.attributes['DW_AT_byte_size'].value}
    if tag == 'DW_TAG_array_type':
        element = _type_layout(die.get_DIE_from_attribute('DW_AT_type'), seen)
        count = 0
        for child in die.iter_children():
            if child.tag == 'DW_TAG_subrange_type':
                if 'DW_AT_count' in child.attributes:
                    count = child.attributes['DW_AT_count'].value
                elif 'DW_AT_upper_bound' in child.attributes:
                    count = child.attributes['DW_AT_upper_bound'].value + 1
        return {'kind': 'array', 'count': count, 'element': element, 'size': count * element.get('size', 0)}
    if tag in ('DW_TAG_structure_type', 'DW_TAG_class_type', 'DW_TAG_union_type'):
        if die.offset in seen:
            return seen[die.offset]
        layout: Layout = {'kind': 'struct', 'size': die.attributes['DW_AT_byte_size'].value if 'DW_AT_byte_size' in die.attributes else 0,
                          'fields': []}
        seen[die.offset] = layout
        for child in die.iter_children():
            if child.tag != 'DW_TAG_member' or 'DW_AT_declaration' in child.attributes or 'DW_AT_external' in child.attributes:
                continue
            field: Layout = {'name': child.attributes['DW_AT_name'].value.decode() if 'DW_AT_name' in child.attributes else '',
                             'offset': child.attributes['DW_AT_data_member_location'].value if 'DW_AT_data_member_location' in child.attributes else 0,
                             'type': _type_layout(child.get_DIE_from_attribute('DW_AT_type'), seen)}
            if 'DW_AT_bit_size' in child.attributes:
                # Bits counted from the start of the struct; in a packed struct the field's storage unit
                # need not be aligned, so the decoder reads just the bytes that the field covers
                field['bit_size'] = child.attributes['DW_AT_bit_size'].value
                bit_offset = child.attributes['DW_AT_data_bit_offset'].value
                field['offset'] = bit_offset // 8
                field['bit_offset'] = bit_offset % 8
            layout['fields'].append(field)
        return layout
    return {'kind': 'unknown', 'size': 0}


def _read_layouts(obj: Path) -> dict[str, Layout]:
    elffile: Any = importlib.import_module('elftools.elf.elffile')      # pyelftools has no type information
    layouts: dict[str, Layout] = {}
    with obj.open('rb') as f:
        dwarf: Any = elffile.ELFFile(f).get_dwarf_info()
        for unit in dwarf.iter_CUs():
            for die in unit.iter_DIEs():
                if die.tag == 'DW_TAG_variable' and 'DW_AT_name' in die.attributes:
                    name = die.attributes['DW_AT_name'].value.decode()
                    if name.startswith('v_') and 'DW_AT_type' in die.attributes:
                        layouts[name[2:]] = _type_layout(die.get_DIE_from_attribute('DW_AT_type'), {})
    return layouts


@cache
def database() -> dict[str, Any]:
    """The message layouts, parameter tables and which message type uses which."""
    key = _source_hash()
    cached = CACHE / f'canmessages-{key}.json'
    if cached.is_file():
        return cast(dict[str, Any], json.loads(cached.read_text()))
    work = CACHE / 'canmessages'
    struct_types = _struct_message_types((CANLIB / 'CanMessageFormats.h').read_text())
    obj = _compile_layouts(work, sorted(struct_types))
    data = {
        'layouts': _read_layouts(obj),
        'structs': {message: name for name, message in struct_types.items()},
        'tables': _dump_tables(work),
        'generic': _generic_tables(),
    }
    CACHE.mkdir(parents=True, exist_ok=True)
    for old in CACHE.glob('canmessages-*.json'):
        old.unlink()
    cached.write_text(json.dumps(data))
    return data


# Decoding

_UINT = {1: '<B', 2: '<H', 4: '<I', 8: '<Q'}
_INT = {1: '<b', 2: '<h', 4: '<i', 8: '<q'}
_FLOAT = {2: '<e', 4: '<f', 8: '<d'}


def _decode_value(layout: Layout, data: bytes, offset: int) -> Any:
    kind = layout['kind']
    size = layout['size']
    # A message may stop part way through an array: it then holds as many elements as were sent
    if kind != 'array' and offset + size > len(data):
        raise IndexError
    if kind in ('uint', 'bool'):
        value = struct.unpack_from(_UINT[size], data, offset)[0]
        return bool(value) if kind == 'bool' else value
    if kind == 'int':
        return struct.unpack_from(_INT[size], data, offset)[0]
    if kind == 'float':
        return struct.unpack_from(_FLOAT[size], data, offset)[0]
    if kind == 'array':
        element = layout['element']
        if element['kind'] in ('uint', 'int') and element['size'] == 1:
            chunk = data[offset:offset + size]
            if element.get('name') == 'char':
                return chunk.split(b'\0', 1)[0].decode(errors='replace')
            return chunk
        values: list[Any] = []
        # A flexible array member (count 0) runs to the end of the frame
        count = layout['count'] or (len(data) - offset) // max(element['size'], 1)
        count = min(count, (len(data) - offset) // max(element['size'], 1))
        for i in range(count):
            try:
                values.append(_decode_value(element, data, offset + i * element['size']))
            except IndexError:
                break
        return values
    if kind == 'struct':
        return _decode_struct(layout, data, offset)
    return None


def _decode_struct(layout: Layout, data: bytes, offset: int = 0) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for field in layout['fields']:
        start = offset + field['offset']
        type_layout = field['type']
        if start >= len(data):
            break                       # variable length messages stop part way
        try:
            if 'bit_size' in field:
                end = start + (field['bit_offset'] + field['bit_size'] + 7) // 8
                if end > len(data):
                    raise IndexError
                raw = int.from_bytes(data[start:end], 'little')
                fields[field['name']] = (raw >> field['bit_offset']) & ((1 << field['bit_size']) - 1)
            elif type_layout['kind'] == 'array' and type_layout['count'] == 0:
                fields[field['name']] = _decode_value(type_layout, data, start)
            elif type_layout['kind'] == 'array' and type_layout['element']['size'] == 1:
                # Byte arrays (data, text) run to the end of the frame
                end = min(len(data), start + type_layout['size'])
                fields[field['name']] = _decode_value(type_layout | {'size': end - start}, data, start)
            else:
                fields[field['name']] = _decode_value(type_layout, data, start)
        except IndexError:
            pass
    return fields


# CanMessageGeneric's parameter types (CanMessageGenericTableFormat.h)
_IS_ARRAY = 0x80


def decode_generic_params(table: list[list[int]], param_map: int, data: bytes) -> dict[str, Any]:
    """The G-code parameters of a CanMessageGeneric, as CanMessageGenericParser reads them."""
    params: dict[str, Any] = {}
    pos = 0
    for letter, ptype, _max in table:
        if param_map == 0:
            break
        present = param_map & 1
        param_map >>= 1
        if not present:
            continue
        name = chr(letter)
        size = ptype & 0x0F
        if ptype & _IS_ARRAY:
            count = data[pos]
            pos += 1
            element = ptype & ~_IS_ARRAY
            values = [_generic_scalar(element, data, pos + i * size) for i in range(count)]
            params[name] = values
            pos += count * size
        elif size == 0:
            end = data.index(0, pos)
            params[name] = data[pos:end].decode(errors='replace')
            pos = end + 1
        else:
            params[name] = _generic_scalar(ptype, data, pos)
            pos += size
    return params


def _generic_scalar(ptype: int, data: bytes, pos: int) -> Any:
    size = ptype & 0x0F
    family = ptype & 0x70
    if family == 0x20 and size == 4:                    # float
        return struct.unpack_from('<f', data, pos)[0]
    if family == 0x20 and size == 1:                    # char
        return chr(data[pos])
    if family == 0x40 and size == 2:                    # float16
        return struct.unpack_from('<e', data, pos)[0]
    if family == 0x10:                                  # signed
        return struct.unpack_from(_INT[size], data, pos)[0]
    return struct.unpack_from(_UINT[size], data, pos)[0]   # unsigned, PWM frequency, local driver


def decode(message_type: str, data: bytes) -> dict[str, Any]:
    """The fields of a message's payload, by name. Unknown message types give {"raw": data}."""
    db = database()
    table_name = db['generic'].get(message_type)
    if table_name and table_name in db['tables'] and len(data) >= 4:
        header = int.from_bytes(data[:4], 'little')
        param_map = header >> 12
        fields: dict[str, Any] = {'requestId': header & 0xFFF, 'paramMap': param_map}
        try:
            fields['params'] = decode_generic_params(db['tables'][table_name], param_map, data[4:])
        except (IndexError, ValueError, struct.error):
            fields['raw'] = data
        return fields
    struct_name = db['structs'].get(message_type)
    if struct_name and struct_name in db['layouts']:
        return _decode_struct(db['layouts'][struct_name], data)
    return {'raw': data}
