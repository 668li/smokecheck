'''Optional Tree-sitter multi-language AST firmware extractor (C / C++ / Arduino / Rust).

``tree-sitter`` and grammar wheels (``tree-sitter-c``, ``tree-sitter-cpp``,
``tree-sitter-rust``) are imported **lazily** inside :func:`_load_ts_parser`
so importing :mod:`smokecheck` never fails when the ``[ast]`` extra is absent.

Follows the Sound-on-Known invariant: only explicit hardware/GPIO/bus/ADC AST
configurations backed by literal constants or direct pin expressions produce
:class:`FirmwarePinIntent` entries; unreferenced macros/enums and dynamic
runtime expressions never fabricate phantom pins.
'''
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..ir.firmware_ir import (
    BusConfig,
    ClockConfig,
    FeatureFlags,
    FirmwareIR,
    FirmwarePinIntent,
)
from ..physics import InputError

_SKIP_DIRS = {
    '.git', 'build', 'cmake-build-debug', 'managed_components',
    'Drivers', 'Middlewares', 'bluepad32', 'target', 'node_modules',
    '__pycache__', '.pio',
}
_SKIP_DIRS_ICASE = {'archiv', 'archive', 'archived'}
_SKIP_FILE_PREFIXES = ('cmsis_', 'core_cm', 'system_stm32', 'system_esp')

_STM32_PIN_MASK_RE = re.compile(r'^GPIO_PIN_(\d+)$')
_STM32_PORT_RE = re.compile(r'^GPIO([A-K])$')
_GPIO_NUM_RE = re.compile(r'^GPIO_NUM_(\d+)$')
_PIN_NAME_RE = re.compile(r'^(?:P[A-K]\d+|GPIO\d+)$')
_PIN_MACRO_WORD_RE = re.compile(
    r'(?:^|_)(?:GPIO|PIN|SDA|SCL|SCK|CLK|MOSI|MISO|TXD?|RXD?|'
    r'ADC|PWM|CS|RST|RESET|EN|LED|BTN|BUTTON|BUZZER|WS|BCLK)(?:_|$|\d)'
)
_HAL_MODES = {
    'GPIO_MODE_INPUT': 'INPUT',
    'GPIO_MODE_IT_RISING': 'INPUT',
    'GPIO_MODE_IT_FALLING': 'INPUT',
    'GPIO_MODE_IT_RISING_FALLING': 'INPUT',
    'GPIO_MODE_EVT_RISING': 'INPUT',
    'GPIO_MODE_EVT_FALLING': 'INPUT',
    'GPIO_MODE_EVT_RISING_FALLING': 'INPUT',
    'GPIO_MODE_OUTPUT_PP': 'OUTPUT_PP',
    'GPIO_MODE_OUTPUT_OD': 'OUTPUT_OD',
    'GPIO_MODE_AF_PP': 'AF_PP',
    'GPIO_MODE_AF_OD': 'AF_OD',
    'GPIO_MODE_ANALOG': 'ANALOG',
    'GPIO_MODE_ANALOG_ADC_CONTROL': 'ANALOG',
}
_HAL_PULLS = {
    'GPIO_NOPULL': 'NONE',
    'GPIO_PULLUP': 'UP',
    'GPIO_PULLDOWN': 'DOWN',
}
_ESP_MODES = {
    'GPIO_MODE_INPUT': 'INPUT',
    'GPIO_MODE_OUTPUT': 'OUTPUT_PP',
    'GPIO_MODE_OUTPUT_OD': 'OUTPUT_OD',
    'GPIO_MODE_INPUT_OUTPUT': 'OUTPUT_PP',
    'GPIO_MODE_INPUT_OUTPUT_OD': 'OUTPUT_OD',
    'GPIO_MODE_DISABLE': 'ANALOG',
}
_ESP_PULL_MODES = {
    'GPIO_PULLUP_ONLY': 'UP',
    'GPIO_PULLDOWN_ONLY': 'DOWN',
    'GPIO_FLOATING': 'NONE',
    'GPIO_PULLUP_PULLDOWN': 'UP',
}


def _load_ts_parser(lang_name: str) -> Optional[Any]:
    """Lazily load ``tree_sitter`` + language grammar inside function scope."""
    try:
        import tree_sitter  # type: ignore[import-not-found]
        if lang_name == 'c':
            import tree_sitter_c as mod  # type: ignore[import-not-found]
        elif lang_name == 'cpp':
            import tree_sitter_cpp as mod  # type: ignore[import-not-found]
        elif lang_name == 'rust':
            import tree_sitter_rust as mod  # type: ignore[import-not-found]
        else:
            return None
        return tree_sitter.Parser(tree_sitter.Language(mod.language()))
    except ImportError:
        return None


def has_tree_sitter() -> bool:
    """Return True if core ``tree_sitter`` and at least the C grammar are importable."""
    return _load_ts_parser('c') is not None


def _text(node: Any, src: bytes) -> str:
    if node is None:
        return ''
    return src[node.start_byte:node.end_byte].decode('utf-8', errors='replace')


def _unwrap_expr(node: Any) -> Any:
    while node is not None and node.type in ('parenthesized_expression', 'cast_expression'):
        if node.type == 'parenthesized_expression':
            inner = [c for c in node.children if c.is_named]
            node = inner[0] if inner else None
        else:
            val = node.child_by_field_name('value')
            if val is None:
                named = [c for c in node.children if c.is_named]
                val = named[-1] if named else None
            node = val
    return node


def _eval_int_node(node: Any, src: bytes, int_consts: Dict[str, int]) -> Optional[int]:
    node = _unwrap_expr(node)
    if node is None:
        return None
    if node.type == 'number_literal' or node.type == 'integer_literal':
        raw = _text(node, src).strip().rstrip('uUlL')
        for suf in ('u8', 'u16', 'u32', 'u64', 'usize', 'i8', 'i16', 'i32', 'i64', 'isize'):
            if raw.endswith(suf):
                raw = raw[:-len(suf)]
                break
        raw = raw.replace('_', '')
        try:
            return int(raw, 0)
        except ValueError:
            return None
    if node.type == 'identifier':
        name = _text(node, src).strip()
        gm = _GPIO_NUM_RE.fullmatch(name)
        if gm:
            return int(gm.group(1))
        return int_consts.get(name)
    if node.type == 'unary_expression':
        txt = _text(node, src).strip()
        if txt.startswith('-'):
            val = _eval_int_node(node.child_by_field_name('argument') or node.children[-1], src, int_consts)
            return -val if val is not None else None
    if node.type == 'binary_expression':
        left = _eval_int_node(node.child_by_field_name('left'), src, int_consts)
        right = _eval_int_node(node.child_by_field_name('right'), src, int_consts)
        op_node = node.child_by_field_name('operator')
        op = _text(op_node, src).strip() if op_node is not None else ''
        if left is not None and right is not None:
            if op == '<<' and 0 <= right <= 63:
                return left << right
            if op == '>>' and 0 <= right <= 63:
                return left >> right
            if op == '|':
                return left | right
            if op == '&':
                return left & right
            if op == '+':
                return left + right
            if op == '-':
                return left - right
            if op == '*':
                return left * right
    return None


def _eval_gpio_bitmask(node: Any, src: bytes, int_consts: Dict[str, int],
                       pin_consts: Dict[str, int]) -> List[int]:
    """Extract GPIO bit indices from ``(1ULL << PIN) | BIT64(PIN2)`` expressions."""
    node = _unwrap_expr(node)
    if node is None:
        return []
    if node.type == 'binary_expression':
        op_node = node.child_by_field_name('operator')
        op = _text(op_node, src).strip() if op_node is not None else ''
        left = node.child_by_field_name('left')
        right = node.child_by_field_name('right')
        if op == '|':
            return _eval_gpio_bitmask(left, src, int_consts, pin_consts) + \
                   _eval_gpio_bitmask(right, src, int_consts, pin_consts)
        if op == '<<':
            lval = _eval_int_node(left, src, int_consts)
            rval = _eval_pin_num(right, src, pin_consts, int_consts)
            if lval == 1 and rval is not None and 0 <= rval <= 55:
                return [rval]
    if node.type == 'call_expression':
        fn_name = _text(node.child_by_field_name('function'), src).strip()
        args = _call_args(node)
        if fn_name in ('BIT64', 'BIT') and len(args) == 1:
            idx = _eval_pin_num(args[0], src, pin_consts, int_consts)
            return [idx] if idx is not None and 0 <= idx <= 55 else []
    val = _eval_int_node(node, src, int_consts)
    if val is not None and val > 0:
        out = [bit for bit in range(56) if val & (1 << bit)]
        if 1 <= len(out) <= 16:
            return out
    return []


def _eval_pin_num(node: Any, src: bytes, pin_consts: Dict[str, int],
                  int_consts: Dict[str, int]) -> Optional[int]:
    node = _unwrap_expr(node)
    if node is None:
        return None
    if node.type == 'identifier':
        ident = _text(node, src).strip()
        gm = _GPIO_NUM_RE.fullmatch(ident)
        if gm:
            return int(gm.group(1))
        if ident in pin_consts:
            return pin_consts[ident]
        if ident in int_consts and _PIN_MACRO_WORD_RE.search(ident.upper()):
            v = int_consts[ident]
            if 0 <= v <= 55:
                return v
    if node.type == 'number_literal':
        val = _eval_int_node(node, src, int_consts)
        if val is not None and 0 <= val <= 55:
            return val
    return None


def _call_args(node: Any) -> List[Any]:
    arg_list = node.child_by_field_name('arguments')
    if arg_list is None:
        return []
    return [c for c in arg_list.children if c.is_named]


def _walk_nodes(node: Any) -> Any:
    stack = [node]
    while stack:
        cur = stack.pop()
        yield cur
        for child in reversed(cur.children):
            stack.append(child)


def _truthy_c(val: str) -> Optional[bool]:
    up = val.strip().upper()
    if up in ('1', 'TRUE', 'GPIO_PULLUP_ENABLE', 'GPIO_PULLDOWN_ENABLE', 'ENABLE'):
        return True
    if up in ('0', 'FALSE', 'GPIO_PULLUP_DISABLE', 'GPIO_PULLDOWN_DISABLE', 'DISABLE'):
        return False
    return None


def _collect_c_constants(tree_root: Any, src: bytes,
                         int_consts: Dict[str, int],
                         pin_consts: Dict[str, int]) -> None:
    """Populate constant maps from preprocessor defines, enums, and const decls."""
    for node in _walk_nodes(tree_root):
        if node.type == 'preproc_def':
            name_n = node.child_by_field_name('name')
            val_n = node.child_by_field_name('value')
            name = _text(name_n, src).strip()
            raw = _text(val_n, src).strip()
            if not name or not raw:
                continue
            gm = _GPIO_NUM_RE.fullmatch(raw.strip('() '))
            if gm:
                num = int(gm.group(1))
                int_consts[name] = num
                if 0 <= num <= 55:
                    pin_consts[name] = num
                continue
            raw_clean = raw.strip('() ').rstrip('uUlL')
            try:
                num = int(raw_clean, 0)
            except ValueError:
                continue
            int_consts[name] = num
            if 0 <= num <= 55 and _PIN_MACRO_WORD_RE.search(name.upper()):
                pin_consts[name] = num

        elif node.type == 'enum_specifier':
            body = node.child_by_field_name('body')
            if body is None:
                continue
            next_val: Optional[int] = 0
            for child in body.children:
                if child.type != 'enumerator':
                    continue
                ename = _text(child.child_by_field_name('name'), src).strip()
                eval_node = child.child_by_field_name('value')
                if eval_node is not None:
                    v = _eval_int_node(eval_node, src, int_consts)
                    if v is None or v < 0:
                        next_val = None
                        continue
                    next_val = v + 1
                else:
                    if next_val is None:
                        continue
                    v = next_val
                    next_val += 1
                if ename:
                    int_consts[ename] = v
                    val_txt = _text(eval_node, src).strip() if eval_node is not None else ''
                    if 0 <= v <= 55 and (_GPIO_NUM_RE.fullmatch(val_txt)
                                         or _PIN_MACRO_WORD_RE.search(ename.upper())):
                        pin_consts[ename] = v

        elif node.type == 'declaration':
            decl_txt = _text(node, src)
            if 'const' not in decl_txt and 'constexpr' not in decl_txt:
                continue
            for child in node.children:
                if child.type == 'init_declarator':
                    ident_n = child.child_by_field_name('declarator')
                    val_n = child.child_by_field_name('value')
                    ident = _text(ident_n, src).strip().lstrip('*& ')
                    if not re.fullmatch(r'[A-Za-z_]\w*', ident):
                        continue
                    v = _eval_int_node(val_n, src, int_consts)
                    if v is not None and v >= 0:
                        int_consts[ident] = v
                        if 0 <= v <= 55 and (_GPIO_NUM_RE.fullmatch(_text(val_n, src).strip())
                                             or _PIN_MACRO_WORD_RE.search(ident.upper())):
                            pin_consts[ident] = v


def _merge_intent(pins: Dict[str, FirmwarePinIntent], intent: FirmwarePinIntent) -> None:
    cur = pins.get(intent.pin_name)
    if cur is None:
        pins[intent.pin_name] = intent
        return
    if cur.mode == 'UNKNOWN' and intent.mode != 'UNKNOWN':
        cur.mode = intent.mode
        cur.source_loc = intent.source_loc
    elif intent.mode in ('OUTPUT_OD', 'AF_OD', 'AF_PP', 'ANALOG') and cur.mode in ('UNKNOWN', 'OUTPUT_PP'):
        cur.mode = intent.mode
        cur.source_loc = intent.source_loc
    if cur.pull == 'UNKNOWN' and intent.pull != 'UNKNOWN':
        cur.pull = intent.pull
    if cur.af_peripheral is None and intent.af_peripheral is not None:
        cur.af_peripheral = intent.af_peripheral
    if cur.bus_name is None and intent.bus_name is not None:
        cur.bus_name = intent.bus_name
    if cur.active_polarity == 'UNKNOWN' and intent.active_polarity != 'UNKNOWN':
        cur.active_polarity = intent.active_polarity


def _hal_pin_indices(expr_text: str) -> List[int]:
    out: List[int] = []
    if 'GPIO_PIN_ALL' in expr_text.upper():
        return out
    for part in expr_text.split('|'):
        m = _STM32_PIN_MASK_RE.match(part.strip())
        if m:
            idx = int(m.group(1))
            if 0 <= idx <= 15 and idx not in out:
                out.append(idx)
    return out


def _af_from_hal_const(alt_text: str) -> Optional[str]:
    up = alt_text.strip().upper()
    m = re.match(r'^GPIO_AF\d+_([A-Z0-9_]+)$', up)
    if m:
        return m.group(1)
    return up if up.startswith(('I2C', 'SPI', 'USART', 'UART', 'TIM', 'CAN', 'FDCAN', 'QSPI', 'OCTOSPI', 'SDMMC', 'SAI')) else None


def _stm32_hal_i2c_addr(node: Any, src: bytes, int_consts: Dict[str, int]) -> Optional[int]:
    node = _unwrap_expr(node)
    if node is None:
        return None
    if node.type == 'binary_expression':
        op = _text(node.child_by_field_name('operator'), src).strip()
        right = _eval_int_node(node.child_by_field_name('right'), src, int_consts)
        if op == '<<' and right == 1:
            addr = _eval_int_node(node.child_by_field_name('left'), src, int_consts)
            if addr is not None and 0x03 <= addr <= 0x77:
                return addr
    val = _eval_int_node(node, src, int_consts)
    if val is not None and 0x06 <= val <= 0xEE:
        return val >> 1
    return None


def _analyze_c_cpp_tree(
    tree_root: Any,
    src: bytes,
    fname: str,
    int_consts: Dict[str, int],
    pin_consts: Dict[str, int],
    pins: Dict[str, FirmwarePinIntent],
    buses: List[BusConfig],
    features: FeatureFlags,
    low_power: List[str],
    notes: List[str],
    *,
    is_espidf: bool,
) -> None:
    # 1. Discover 1-hop intra-file helper wrappers f(pin, ...) -> gpio_set_level / analogRead / pinMode
    helper_wrappers: Dict[str, Tuple[int, str, str]] = {}
    for fn_node in _walk_nodes(tree_root):
        if fn_node.type != 'function_definition':
            continue
        declarator = fn_node.child_by_field_name('declarator')
        if declarator is None:
            continue
        fn_name_n = declarator.child_by_field_name('declarator')
        fn_name = _text(fn_name_n, src).strip().lstrip('*')
        params_n = declarator.child_by_field_name('parameters')
        if not fn_name or params_n is None:
            continue
        param_names: List[str] = []
        for ch in params_n.children:
            if ch.type == 'parameter_declaration':
                pdecl = ch.child_by_field_name('declarator')
                if pdecl is not None:
                    param_names.append(_text(pdecl, src).strip().lstrip('*&'))
        if not param_names:
            continue
        body_n = fn_node.child_by_field_name('body')
        if body_n is None:
            continue
        for call in _walk_nodes(body_n):
            if call.type != 'call_expression':
                continue
            cname = _text(call.child_by_field_name('function'), src).strip()
            cargs = _call_args(call)
            if not cargs:
                continue
            first_arg = _unwrap_expr(cargs[0])
            if first_arg is None or first_arg.type != 'identifier':
                continue
            arg_id = _text(first_arg, src).strip()
            if arg_id not in param_names:
                continue
            p_idx = param_names.index(arg_id)
            if cname in ('analogRead', 'analogReadMilliVolts'):
                helper_wrappers[fn_name] = (p_idx, 'ANALOG', 'UNKNOWN')
                break
            if cname == 'gpio_set_level':
                helper_wrappers[fn_name] = (p_idx, 'OUTPUT_PP', 'UNKNOWN')
                break

    # 2. Walk statements per function (including C++ linkage/namespace/class methods)
    scopes = [n for n in _walk_nodes(tree_root) if n.type == 'function_definition']
    if not scopes:
        scopes = [tree_root]

    i2c_targets_7bit: List[int] = []
    # Collect explicit 7-bit device addresses across file first
    for node in _walk_nodes(tree_root):
        if node.type == 'initializer_pair':
            designator = _text(node.child_by_field_name('designator'), src).strip()
            if designator == '.device_address':
                val = _eval_int_node(node.child_by_field_name('value'), src, int_consts)
                if val is not None and 0x03 <= val <= 0x77 and val not in i2c_targets_7bit:
                    i2c_targets_7bit.append(val)
        elif node.type == 'call_expression':
            cname = _text(node.child_by_field_name('function'), src).strip()
            args = _call_args(node)
            if cname in ('i2c_master_write_to_device', 'i2c_master_read_from_device',
                         'i2c_master_write_read_device', 'i2c_master_probe') and len(args) >= 2:
                val = _eval_int_node(args[1], src, int_consts)
                if val is not None and 0x03 <= val <= 0x77 and val not in i2c_targets_7bit:
                    i2c_targets_7bit.append(val)
            elif cname.endswith('beginTransmission') and len(args) >= 1:
                val = _eval_int_node(args[0], src, int_consts)
                if val is not None and 0x03 <= val <= 0x77 and val not in i2c_targets_7bit:
                    i2c_targets_7bit.append(val)
            elif cname in ('HAL_I2C_Master_Transmit', 'HAL_I2C_Master_Receive',
                           'HAL_I2C_Mem_Read', 'HAL_I2C_Mem_Write',
                           'HAL_I2C_IsDeviceReady', 'HAL_I2C_Master_Transmit_IT',
                           'HAL_I2C_Master_Receive_IT') and len(args) >= 2:
                val = _stm32_hal_i2c_addr(args[1], src, int_consts)
                if val is not None and val not in i2c_targets_7bit:
                    i2c_targets_7bit.append(val)

    for scope in scopes:
        # Track struct variable field dictionaries inside this function scope
        struct_vars: Dict[str, Dict[str, Any]] = {}
        adc2_handles: set = set()

        def walk_stmt_order(node: Any) -> None:
            if node.type == 'declaration':
                for ch in node.children:
                    if ch.type == 'init_declarator':
                        var_n = ch.child_by_field_name('declarator')
                        val_n = ch.child_by_field_name('value')
                        var = _text(var_n, src).strip().lstrip('*&')
                        fields: Dict[str, Any] = {}
                        if val_n is not None and val_n.type == 'initializer_list':
                            for item in val_n.children:
                                if item.type == 'initializer_pair':
                                    d = _text(item.child_by_field_name('designator'), src).lstrip('.').strip()
                                    fields[d] = item.child_by_field_name('value')
                        if var:
                            struct_vars[var] = fields
                        if 'ADC_UNIT_2' in _text(val_n, src):
                            adc2_handles.add(var)

            elif node.type == 'assignment_expression':
                left = node.child_by_field_name('left')
                right = node.child_by_field_name('right')
                if left is not None and left.type == 'field_expression':
                    obj = _text(left.child_by_field_name('argument'), src).strip()
                    fld = _text(left.child_by_field_name('field'), src).strip()
                    if obj and fld:
                        struct_vars.setdefault(obj, {})[fld] = right

            elif node.type == 'call_expression':
                fn_node = node.child_by_field_name('function')
                fn = _text(fn_node, src).strip()
                args = _call_args(node)
                lineno = node.start_point[0] + 1
                loc = f'{fname}:{lineno}'

                # STM32 HAL_GPIO_Init(GPIOx, &GPIO_InitStruct)
                if fn == 'HAL_GPIO_Init' and len(args) >= 2:
                    port_m = _STM32_PORT_RE.match(_text(args[0], src).strip())
                    st_var = _text(args[1], src).strip().lstrip('& ')
                    if port_m and st_var in struct_vars:
                        port = port_m.group(1)
                        st = struct_vars[st_var]
                        indices = _hal_pin_indices(_text(st.get('Pin'), src))
                        mode = _HAL_MODES.get(_text(st.get('Mode'), src).strip(), 'UNKNOWN')
                        pull = _HAL_PULLS.get(_text(st.get('Pull'), src).strip(), 'UNKNOWN')
                        af = _af_from_hal_const(_text(st.get('Alternate'), src)) if mode in ('AF_PP', 'AF_OD') else None
                        for idx in indices:
                            _merge_intent(pins, FirmwarePinIntent(
                                pin_name=f'P{port}{idx}',
                                source_loc=loc,
                                mode=mode,
                                pull=pull,
                                af_peripheral=af,
                            ))

                # STM32 HAL sleep
                elif fn in ('HAL_PWR_EnterSTOPMode', 'HAL_PWR_EnterSTANDBYMode',
                            'HAL_PWR_EnterSLEEPMode', 'HAL_PWREx_EnterSTOP2Mode'):
                    low_power.append(f'{fn}@{loc}')

                # ESP-IDF gpio_config(&io)
                elif fn == 'gpio_config' and len(args) == 1:
                    st_var = _text(args[0], src).strip().lstrip('& ')
                    st = struct_vars.get(st_var, {})
                    if 'pin_bit_mask' in st:
                        mode = _ESP_MODES.get(_text(st.get('mode'), src).strip(), 'UNKNOWN')
                        pu_val = _truthy_c(_text(st.get('pull_up_en'), src))
                        pd_val = _truthy_c(_text(st.get('pull_down_en'), src))
                        pull = 'UP' if pu_val is True else (
                            'DOWN' if pd_val is True else ('NONE' if pu_val is False else 'UNKNOWN')
                        )
                        for num in _eval_gpio_bitmask(st['pin_bit_mask'], src, int_consts, pin_consts):
                            _merge_intent(pins, FirmwarePinIntent(
                                pin_name=f'GPIO{num}', source_loc=loc, mode=mode, pull=pull,
                            ))

                # ESP-IDF gpio_set_direction / gpio_set_pull_mode / gpio_set_level
                elif fn == 'gpio_set_direction' and len(args) >= 2:
                    pnum = _eval_pin_num(args[0], src, pin_consts, int_consts)
                    if pnum is not None:
                        mode = _ESP_MODES.get(_text(args[1], src).strip(), 'UNKNOWN')
                        _merge_intent(pins, FirmwarePinIntent(
                            pin_name=f'GPIO{pnum}', source_loc=loc, mode=mode,
                        ))
                elif fn == 'gpio_set_pull_mode' and len(args) >= 2:
                    pnum = _eval_pin_num(args[0], src, pin_consts, int_consts)
                    if pnum is not None:
                        pull = _ESP_PULL_MODES.get(_text(args[1], src).strip(), 'UNKNOWN')
                        _merge_intent(pins, FirmwarePinIntent(
                            pin_name=f'GPIO{pnum}', source_loc=loc, pull=pull,
                        ))
                elif fn == 'gpio_set_level' and len(args) >= 2:
                    pnum = _eval_pin_num(args[0], src, pin_consts, int_consts)
                    if pnum is not None:
                        lvl_val = _eval_int_node(args[1], src, int_consts)
                        pol = 'HIGH' if lvl_val == 1 else ('LOW' if lvl_val == 0 else 'UNKNOWN')
                        _merge_intent(pins, FirmwarePinIntent(
                            pin_name=f'GPIO{pnum}', source_loc=loc, mode='OUTPUT_PP', active_polarity=pol,
                        ))

                # ESP-IDF Wi-Fi / sleep / ADC
                elif fn in ('esp_wifi_init', 'esp_wifi_start', 'esp_wifi_connect'):
                    features.wifi_enabled = True
                    if not features.source_loc:
                        features.source_loc = loc
                elif fn in ('esp_deep_sleep_start', 'esp_light_sleep_start'):
                    low_power.append(f'esp_sleep@{loc}')
                elif fn == 'adc_oneshot_new_unit' and len(args) >= 2:
                    cfg_var = _text(args[0], src).strip().lstrip('& ')
                    h_var = _text(args[1], src).strip().lstrip('& ')
                    if cfg_var in adc2_handles or 'ADC_UNIT_2' in _text(args[0], src):
                        adc2_handles.add(h_var)
                elif fn == 'adc_oneshot_config_channel' and len(args) >= 2:
                    h_var = _text(args[0], src).strip()
                    ch_m = re.match(r'^ADC_CHANNEL_(\d+)$', _text(args[1], src).strip())
                    if ch_m and h_var in adc2_handles:
                        notes.append(f'ADC2_CHANNEL_{int(ch_m.group(1))} configured at {loc}')

                # Arduino pinMode / digitalWrite / analogRead / Wire.begin / SPI.begin
                elif fn == 'pinMode' and len(args) >= 2:
                    pnum = _eval_pin_num(args[0], src, pin_consts, int_consts)
                    if pnum is not None:
                        amode = _text(args[1], src).strip()
                        mode, pull = 'UNKNOWN', 'UNKNOWN'
                        if amode == 'OUTPUT':
                            mode = 'OUTPUT_PP'
                        elif amode == 'OUTPUT_OPEN_DRAIN':
                            mode = 'OUTPUT_OD'
                        elif amode == 'INPUT_PULLUP':
                            mode, pull = 'INPUT', 'UP'
                        elif amode == 'INPUT_PULLDOWN':
                            mode, pull = 'INPUT', 'DOWN'
                        elif amode == 'INPUT':
                            mode, pull = 'INPUT', 'NONE'
                        _merge_intent(pins, FirmwarePinIntent(
                            pin_name=f'GPIO{pnum}', source_loc=loc, mode=mode, pull=pull,
                        ))
                elif fn == 'digitalWrite' and len(args) >= 2:
                    pnum = _eval_pin_num(args[0], src, pin_consts, int_consts)
                    if pnum is not None:
                        val_txt = _text(args[1], src).strip()
                        pol = 'HIGH' if val_txt in ('HIGH', '1', 'true') else (
                            'LOW' if val_txt in ('LOW', '0', 'false') else 'UNKNOWN'
                        )
                        _merge_intent(pins, FirmwarePinIntent(
                            pin_name=f'GPIO{pnum}', source_loc=loc, mode='OUTPUT_PP', active_polarity=pol,
                        ))
                elif fn in ('analogRead', 'analogReadMilliVolts') and len(args) >= 1:
                    pnum = _eval_pin_num(args[0], src, pin_consts, int_consts)
                    if pnum is not None:
                        _merge_intent(pins, FirmwarePinIntent(
                            pin_name=f'GPIO{pnum}', source_loc=loc, mode='ANALOG', af_peripheral='ADC',
                        ))
                elif fn in ('Wire.begin', 'Wire1.begin') and len(args) >= 2:
                    sda_n = _eval_pin_num(args[0], src, pin_consts, int_consts)
                    scl_n = _eval_pin_num(args[1], src, pin_consts, int_consts)
                    freq = _eval_int_node(args[2], src, int_consts) if len(args) >= 3 else None
                    bus_inst = fn.split('.', 1)[0]
                    bus_pins: Dict[str, str] = {}
                    if sda_n is not None:
                        bus_pins['sda'] = f'GPIO{sda_n}'
                        _merge_intent(pins, FirmwarePinIntent(
                            pin_name=f'GPIO{sda_n}', source_loc=loc, mode='AF_OD',
                            pull='UNKNOWN', af_peripheral='I2C_SDA', bus_name=bus_inst,
                        ))
                    if scl_n is not None:
                        bus_pins['scl'] = f'GPIO{scl_n}'
                        _merge_intent(pins, FirmwarePinIntent(
                            pin_name=f'GPIO{scl_n}', source_loc=loc, mode='AF_OD',
                            pull='UNKNOWN', af_peripheral='I2C_SCL', bus_name=bus_inst,
                        ))
                    if bus_pins:
                        buses.append(BusConfig(
                            bus_type='I2C', instance=bus_inst, pins=bus_pins,
                            speed_hz=freq, i2c_targets_7bit=tuple(i2c_targets_7bit),
                            source_loc=loc,
                        ))
                elif fn in ('SPI.begin', 'SPI1.begin') and len(args) >= 3:
                    sck_n = _eval_pin_num(args[0], src, pin_consts, int_consts)
                    miso_n = _eval_pin_num(args[1], src, pin_consts, int_consts)
                    mosi_n = _eval_pin_num(args[2], src, pin_consts, int_consts)
                    bus_inst = fn.split('.', 1)[0]
                    bus_pins = {}
                    for role, num, md in (('sck', sck_n, 'AF_PP'), ('miso', miso_n, 'INPUT'), ('mosi', mosi_n, 'AF_PP')):
                        if num is not None:
                            bus_pins[role] = f'GPIO{num}'
                            _merge_intent(pins, FirmwarePinIntent(
                                pin_name=f'GPIO{num}', source_loc=loc, mode=md,
                                pull='NONE', af_peripheral=f'SPI_{role.upper()}', bus_name=bus_inst,
                            ))
                    if bus_pins:
                        buses.append(BusConfig(bus_type='SPI', instance=bus_inst, pins=bus_pins, source_loc=loc))
                elif fn in helper_wrappers:
                    p_idx, w_mode, w_pull = helper_wrappers[fn]
                    if p_idx < len(args):
                        pnum = _eval_pin_num(args[p_idx], src, pin_consts, int_consts)
                        if pnum is not None:
                            _merge_intent(pins, FirmwarePinIntent(
                                pin_name=f'GPIO{pnum}', source_loc=loc, mode=w_mode, pull=w_pull,
                            ))

            for child in node.children:
                walk_stmt_order(child)

        walk_stmt_order(scope)

        # Also extract struct_vars configured for ESP-IDF i2c_param_config / i2c_new_master_bus
        for st_var, st in struct_vars.items():
            if 'sda_io_num' in st or 'scl_io_num' in st:
                sda_n = _eval_pin_num(st.get('sda_io_num'), src, pin_consts, int_consts)
                scl_n = _eval_pin_num(st.get('scl_io_num'), src, pin_consts, int_consts)
                pu_bus = _truthy_c(_text(st.get('enable_internal_pullup'), src))
                pu_sda = _truthy_c(_text(st.get('sda_pullup_en'), src))
                pu_scl = _truthy_c(_text(st.get('scl_pullup_en'), src))
                spd = _eval_int_node(st.get('clk_speed'), src, int_consts)
                bus_pins: Dict[str, str] = {}
                if sda_n is not None:
                    bus_pins['sda'] = f'GPIO{sda_n}'
                    p_ef = pu_sda if pu_sda is not None else pu_bus
                    _merge_intent(pins, FirmwarePinIntent(
                        pin_name=f'GPIO{sda_n}', source_loc=f'{fname}:1', mode='AF_OD',
                        pull=('UP' if p_ef is True else 'NONE'), af_peripheral='I2C_SDA', bus_name=st_var,
                    ))
                if scl_n is not None:
                    bus_pins['scl'] = f'GPIO{scl_n}'
                    p_ef = pu_scl if pu_scl is not None else pu_bus
                    _merge_intent(pins, FirmwarePinIntent(
                        pin_name=f'GPIO{scl_n}', source_loc=f'{fname}:1', mode='AF_OD',
                        pull=('UP' if p_ef is True else 'NONE'), af_peripheral='I2C_SCL', bus_name=st_var,
                    ))
                if bus_pins and not any(b.instance == st_var and b.source_loc.startswith(f'{fname}:') for b in buses):
                    buses.append(BusConfig(
                        bus_type='I2C', instance=st_var, pins=bus_pins,
                        speed_hz=spd, i2c_targets_7bit=tuple(i2c_targets_7bit),
                        source_loc=f'{fname}:1',
                    ))
            elif 'sclk_io_num' in st or 'mosi_io_num' in st:
                bus_pins = {}
                for role, fld in (('sck', 'sclk_io_num'), ('mosi', 'mosi_io_num'),
                                  ('miso', 'miso_io_num'), ('io2', 'quadwp_io_num'), ('io3', 'quadhd_io_num')):
                    if fld in st:
                        num = _eval_pin_num(st[fld], src, pin_consts, int_consts)
                        if num is not None:
                            bus_pins[role] = f'GPIO{num}'
                if bus_pins and not any(b.instance == st_var and b.source_loc.startswith(f'{fname}:') for b in buses):
                    is_qspi = 'io2' in bus_pins or 'io3' in bus_pins
                    btype = 'QSPI' if is_qspi else 'SPI'
                    for role, pname in bus_pins.items():
                        _merge_intent(pins, FirmwarePinIntent(
                            pin_name=pname, source_loc=f'{fname}:1',
                            mode=('INPUT' if role == 'miso' else 'AF_PP'),
                            pull='NONE', af_peripheral=f'{btype}_{role.upper()}', bus_name=st_var,
                        ))
                    buses.append(BusConfig(bus_type=btype, instance=st_var, pins=bus_pins, source_loc=f'{fname}:1'))


def _rust_pin_token(node: Any, src: bytes, pin_aliases: Dict[str, str]) -> Optional[str]:
    if node is None:
        return None
    raw = _text(node, src).strip()
    if raw in pin_aliases:
        return pin_aliases[raw]
    # Unwrap method calls like p.PA10.degrade() or pin.into()
    while node.type == 'call_expression':
        fn = node.child_by_field_name('function')
        if fn is not None and fn.type == 'field_expression':
            meth = _text(fn.child_by_field_name('field'), src).strip()
            if meth in ('degrade', 'into', 'clone', 'into_ref'):
                node = fn.child_by_field_name('value')
                continue
        break
    if node.type == 'field_expression':
        fld = _text(node.child_by_field_name('field'), src).strip().upper()
        if _PIN_NAME_RE.fullmatch(fld):
            return fld
    if node.type == 'identifier':
        ident = _text(node, src).strip()
        if ident in pin_aliases:
            return pin_aliases[ident]
        if _PIN_NAME_RE.fullmatch(ident.upper()):
            return ident.upper()
    return None


def _rust_pull(node: Any, src: bytes) -> str:
    txt = _text(node, src)
    if 'Pull::Up' in txt:
        return 'UP'
    if 'Pull::Down' in txt:
        return 'DOWN'
    if 'Pull::None' in txt:
        return 'NONE'
    return 'UNKNOWN'


def _rust_level(node: Any, src: bytes) -> str:
    txt = _text(node, src)
    if 'Level::High' in txt or 'High' == txt.strip():
        return 'HIGH'
    if 'Level::Low' in txt or 'Low' == txt.strip():
        return 'LOW'
    return 'UNKNOWN'


def _rust_periph_token(node: Any, src: bytes) -> Optional[str]:
    if node is None:
        return None
    if node.type == 'field_expression':
        fld = _text(node.child_by_field_name('field'), src).strip().upper()
        if re.fullmatch(r'(?:I2C|SPI|USART|UART|ADC)\d*', fld):
            return fld
    raw = _text(node, src).strip().upper()
    m = re.search(r'\b((?:I2C|SPI|USART|UART)\d+)\b', raw)
    return m.group(1) if m else None


def _analyze_rust_tree(
    tree_root: Any,
    src: bytes,
    fname: str,
    pins: Dict[str, FirmwarePinIntent],
    buses: List[BusConfig],
    clock: ClockConfig,
    low_power: List[str],
) -> None:
    pin_aliases: Dict[str, str] = {}
    for node in _walk_nodes(tree_root):
        if node.type == 'let_declaration':
            pat = _text(node.child_by_field_name('pattern'), src).strip().removeprefix('mut ').strip()
            val = node.child_by_field_name('value')
            if re.fullmatch(r'[A-Za-z_]\w*', pat) and val is not None:
                tok = _rust_pin_token(val, src, pin_aliases)
                if tok:
                    pin_aliases[pat] = tok

    for node in _walk_nodes(tree_root):
        if node.type == 'assignment_expression':
            left = _text(node.child_by_field_name('left'), src).strip()
            right = _text(node.child_by_field_name('right'), src).strip()
            if left.endswith('.rcc.hse') and 'Some(' in right:
                clock.hse_enabled = True
                clock.source_loc = f'{fname}:{node.start_point[0] + 1}'
                hm = re.search(r'(?:Hertz|mhz|khz)\s*\(\s*([0-9_]+)\s*\)', right, re.IGNORECASE)
                if hm:
                    val = float(hm.group(1).replace('_', ''))
                    if 'mhz(' in right.lower():
                        val *= 1_000_000.0
                    elif 'khz(' in right.lower():
                        val *= 1_000.0
                    clock.hse_freq_hz = val

        if node.type != 'call_expression':
            continue
        fn_txt = _text(node.child_by_field_name('function'), src).strip()
        args = _call_args(node)
        lineno = node.start_point[0] + 1
        loc = f'{fname}:{lineno}'
        short = fn_txt.rsplit('::', 1)[-1]
        prefix = fn_txt.rsplit('::', 1)[0].rsplit('::', 1)[-1] if '::' in fn_txt else ''

        if prefix == 'Output' and short.startswith('new') and len(args) >= 2:
            pname = _rust_pin_token(args[0], src, pin_aliases)
            if pname:
                _merge_intent(pins, FirmwarePinIntent(
                    pin_name=pname, source_loc=loc, mode='OUTPUT_PP',
                    active_polarity=_rust_level(args[1], src),
                ))
        elif prefix == 'OutputOpenDrain' and short.startswith('new') and len(args) >= 2:
            pname = _rust_pin_token(args[0], src, pin_aliases)
            if pname:
                _merge_intent(pins, FirmwarePinIntent(
                    pin_name=pname, source_loc=loc, mode='OUTPUT_OD',
                    active_polarity=_rust_level(args[1], src),
                ))
        elif prefix == 'Input' and short.startswith('new') and len(args) >= 2:
            pname = _rust_pin_token(args[0], src, pin_aliases)
            if pname:
                _merge_intent(pins, FirmwarePinIntent(
                    pin_name=pname, source_loc=loc, mode='INPUT',
                    pull=_rust_pull(args[1], src),
                ))
        elif prefix == 'Flex' and short.startswith('new') and len(args) >= 1:
            pname = _rust_pin_token(args[0], src, pin_aliases)
            if pname:
                _merge_intent(pins, FirmwarePinIntent(
                    pin_name=pname, source_loc=loc, mode='INPUT',
                ))
        elif prefix == 'I2c' and short.startswith('new') and len(args) >= 3:
            bus_inst = _rust_periph_token(args[0], src) or 'I2C'
            scl = _rust_pin_token(args[1], src, pin_aliases)
            sda = _rust_pin_token(args[2], src, pin_aliases)
            bpins: Dict[str, str] = {}
            if scl:
                bpins['scl'] = scl
                _merge_intent(pins, FirmwarePinIntent(
                    pin_name=scl, source_loc=loc, mode='AF_OD',
                    af_peripheral=f'{bus_inst}_SCL', bus_name=bus_inst,
                ))
            if sda:
                bpins['sda'] = sda
                _merge_intent(pins, FirmwarePinIntent(
                    pin_name=sda, source_loc=loc, mode='AF_OD',
                    af_peripheral=f'{bus_inst}_SDA', bus_name=bus_inst,
                ))
            if bpins:
                buses.append(BusConfig(bus_type='I2C', instance=bus_inst, pins=bpins, source_loc=loc))
        elif prefix == 'Spi' and short.startswith('new') and len(args) >= 4:
            bus_inst = _rust_periph_token(args[0], src) or 'SPI'
            sck = _rust_pin_token(args[1], src, pin_aliases)
            mosi = _rust_pin_token(args[2], src, pin_aliases)
            miso = _rust_pin_token(args[3], src, pin_aliases)
            bpins = {}
            for role, pn, md in (('sck', sck, 'AF_PP'), ('mosi', mosi, 'AF_PP'), ('miso', miso, 'INPUT')):
                if pn:
                    bpins[role] = pn
                    _merge_intent(pins, FirmwarePinIntent(
                        pin_name=pn, source_loc=loc, mode=md,
                        af_peripheral=f'{bus_inst}_{role.upper()}', bus_name=bus_inst,
                    ))
            if bpins:
                buses.append(BusConfig(bus_type='SPI', instance=bus_inst, pins=bpins, source_loc=loc))
        elif short in ('wfe', 'enter_stop', 'low_power'):
            low_power.append(f'{fn_txt}@{loc}')


def _subproject_root(file_path: Path, base_dir: Path) -> Path:
    """Return enclosing firmware subproject root so multi-board repos stay isolated."""
    if not base_dir.is_dir():
        return file_path
    markers = ('platformio.ini', 'sdkconfig', 'sdkconfig.defaults', 'cargo.toml')
    cur = file_path.parent
    while cur != base_dir and base_dir in cur.parents:
        try:
            names = {e.name.lower() for e in cur.iterdir()}
        except OSError:
            names = set()
        if (names & set(markers)) or any(n.endswith(('.ioc', '.ino')) for n in names):
            return cur
        cur = cur.parent
    # Fallback without hard marker: isolate siblings under a top-level board/fw bucket if multiple subdirs exist
    rel_parts = file_path.relative_to(base_dir).parts[:-1]
    if len(rel_parts) >= 2 and rel_parts[0].lower() in ('firmware', 'fw', 'software', 'sw'):
        sub = base_dir / rel_parts[0] / rel_parts[1]
        if rel_parts[1].lower() not in ('src', 'inc', 'include', 'main', 'core', 'app', 'drivers', 'components', 'lib'):
            return sub
    return base_dir


def _collect_source_files(path_or_dir: Path) -> List[Path]:
    if path_or_dir.is_file():
        return [path_or_dir]
    out: List[Path] = []
    for p in sorted(path_or_dir.rglob('*')):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(path_or_dir).parts
        if any(part in _SKIP_DIRS or part.lower() in _SKIP_DIRS_ICASE for part in rel_parts):
            continue
        if p.name.lower().startswith(_SKIP_FILE_PREFIXES):
            continue
        if p.suffix.lower() in ('.c', '.h', '.cpp', '.hpp', '.ino', '.rs'):
            out.append(p)
    return out


def parse_firmware_ast(path_or_dir: Any, *, require_tree_sitter: bool = False) -> Optional[FirmwareIR]:
    """Parse C / C++ / Arduino / Rust firmware into :class:`FirmwareIR` using Tree-sitter.

    Returns ``None`` when ``tree-sitter`` is not installed unless
    ``require_tree_sitter=True`` (which raises :class:`InputError`).
    """
    p = Path(path_or_dir)
    if not p.exists():
        raise InputError(f'{p}: firmware path not found')
    c_parser = _load_ts_parser('c')
    cpp_parser = _load_ts_parser('cpp')
    rust_parser = _load_ts_parser('rust')
    if c_parser is None and cpp_parser is None and rust_parser is None:
        if require_tree_sitter:
            raise InputError(
                'tree-sitter optional dependency not installed; install with '
                '`pip install "smokecheck[ast]"`'
            )
        return None

    files = _collect_source_files(p)
    if not files:
        return None

    base_dir = p if p.is_dir() else p.parent
    scoped_int: Dict[Path, Dict[str, int]] = {}
    scoped_pin: Dict[Path, Dict[str, int]] = {}
    parsed_c_trees: List[Tuple[Path, Path, Any, bytes, bool]] = []
    rust_trees: List[Tuple[Path, Any, bytes]] = []
    has_stm32_hal = False
    has_arduino = False
    has_espidf = False
    has_rust = False

    for f in files:
        suf = f.suffix.lower()
        try:
            raw = f.read_bytes()
        except OSError as exc:
            raise InputError(f'{f}: cannot read file ({exc.strerror})') from exc
        txt_preview = raw[:4096].decode('utf-8', errors='ignore')
        file_stm32 = ('HAL_GPIO_Init' in txt_preview or 'stm32' in txt_preview.lower())
        file_arduino = (suf == '.ino' or 'Arduino.h' in txt_preview or 'Wire.begin' in txt_preview or 'pinMode(' in txt_preview)
        file_espidf = ('driver/gpio.h' in txt_preview or 'gpio_config_t' in txt_preview or 'esp_err.h' in txt_preview)
        has_stm32_hal = has_stm32_hal or file_stm32
        has_arduino = has_arduino or file_arduino
        has_espidf = has_espidf or file_espidf

        if suf == '.rs' and rust_parser is not None:
            has_rust = True
            rust_trees.append((f, rust_parser.parse(raw), raw))
        elif suf in ('.c', '.h', '.cpp', '.hpp', '.ino'):
            parser = cpp_parser if (suf in ('.cpp', '.hpp', '.ino') and cpp_parser is not None) else c_parser
            if parser is None:
                continue
            tree = parser.parse(raw)
            sp_root = _subproject_root(f, base_dir)
            s_int = scoped_int.setdefault(sp_root, {})
            s_pin = scoped_pin.setdefault(sp_root, {})
            _collect_c_constants(tree.root_node, raw, s_int, s_pin)
            parsed_c_trees.append((f, sp_root, tree, raw, file_espidf))

    pins: Dict[str, FirmwarePinIntent] = {}
    buses: List[BusConfig] = []
    clock = ClockConfig()
    features = FeatureFlags()
    low_power: List[str] = []
    notes: List[str] = []

    for f, sp_root, tree, raw, esp_flag in parsed_c_trees:
        # Subproject constants take precedence over global fallback constants; own file constants win locally
        local_int: Dict[str, int] = dict(scoped_int.get(sp_root, {}))
        local_pin: Dict[str, int] = dict(scoped_pin.get(sp_root, {}))
        _collect_c_constants(tree.root_node, raw, local_int, local_pin)
        _analyze_c_cpp_tree(
            tree.root_node, raw, f.name, local_int, local_pin,
            pins, buses, features, low_power, notes, is_espidf=esp_flag,
        )

    for f, tree, raw in rust_trees:
        _analyze_rust_tree(tree.root_node, raw, f.name, pins, buses, clock, low_power)

    features.low_power_modes = tuple(dict.fromkeys(low_power))

    if has_rust and not parsed_c_trees:
        kind = 'rust-embassy-ast'
    elif has_stm32_hal and not has_espidf:
        kind = 'stm32-hal-ast'
    elif has_arduino and not has_espidf:
        kind = 'arduino-ast'
    elif has_espidf:
        kind = 'espidf-ast'
    else:
        kind = 'c-ast'

    if not pins and not buses and clock.hse_enabled is None and features.wifi_enabled is None:
        return None

    return FirmwareIR(
        source_kind=kind,
        source_files=tuple(f.name for f in files[:24]),
        mcu_target=None,
        pins=pins,
        buses=buses,
        clock=clock,
        features=features,
        notes=notes,
    )
