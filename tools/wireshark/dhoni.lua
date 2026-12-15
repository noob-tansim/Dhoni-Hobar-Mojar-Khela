--[[
dhoni.lua - Wireshark dissector for the "ধনী হবার মজার খেলা" game protocol (CSE-3111, F20)

WHAT IT SHOWS
  Our protocol runs on TCP (default port 5050). TCP is a byte stream, so every
  message is framed as:
        +----------------------+------------------------------------------+
        | length (4 bytes, BE) | UTF-8 JSON {v,type,seq,ts,data,ref?}     |
        +----------------------+------------------------------------------+
  This dissector uses Wireshark's dissect_tcp_pdus() to undo exactly that framing:
  one message split over several TCP segments is reassembled, and several
  messages glued into one segment are shown one by one. The Info column reads
  e.g.  "ROLL #7"  or  "OK #8 ref=#7"  (ref = the seq of the request it answers).

INSTALL (pick one)
  1. Permanent: copy this file into your "Personal Lua Plugins" folder.
     Find it in Wireshark: Help -> About Wireshark -> Folders -> Personal Lua Plugins
     (on Windows usually  %APPDATA%\Wireshark\plugins\ ). Create the folder if it
     does not exist, then restart Wireshark (or Analyze -> Reload Lua Plugins, Ctrl+Shift+L).
  2. One-off from the command line:
        wireshark -X lua_script:C:\path\to\dhoni.lua
        "C:\Program Files\Wireshark\tshark.exe" -X lua_script:C:\path\to\dhoni.lua -r capture.pcap -V
     (tshark needs an ABSOLUTE path after lua_script: or a path relative to the current folder.)

USE
  * Server on another port?  Edit -> Preferences -> Protocols -> DHONI -> TCP port,
    or on the command line:  -o dhoni.port:6301
    The heuristic (on by default) also recognises the protocol on ANY TCP port,
    because every frame starts with a sane length followed by  {"v":
  * Display filters:  dhoni      dhoni.type == "ROLL"      dhoni.ref == 7
                      dhoni.code == "NOT_YOUR_TURN"      dhoni.seq > 10
  * Capturing a game on ONE laptop (127.0.0.1) needs Npcap's loopback adapter:
    choose "Adapter for loopback traffic capture" (\Device\NPF_Loopback).

Works with Wireshark 3.x and 4.x (Lua 5.2 - 5.4). No other files needed.
]]

local dhoni = Proto("dhoni", "Dhoni Hobar Mojar Khela game protocol")

local HEADER_LEN = 4
local MAX_FRAME = 64 * 1024        -- same limit as common.MAX_FRAME_BYTES

local pf = {
    len  = ProtoField.uint32("dhoni.len", "Body length", base.DEC, nil, nil,
                             "4-byte big-endian length prefix (bytes of JSON that follow)"),
    v    = ProtoField.uint32("dhoni.v", "Protocol version", base.DEC),
    type = ProtoField.string("dhoni.type", "Message type"),
    seq  = ProtoField.uint32("dhoni.seq", "Sequence number", base.DEC, nil, nil,
                             "Per-sender message counter"),
    ref  = ProtoField.uint32("dhoni.ref", "Answers seq (ref)", base.DEC, nil, nil,
                             "The seq of the request this OK/ERROR/WELCOME acknowledges"),
    ts   = ProtoField.double("dhoni.ts", "Sender timestamp (Unix seconds)"),
    code = ProtoField.string("dhoni.code", "Error code"),
    json = ProtoField.string("dhoni.json", "JSON body", base.UNICODE),
}
dhoni.fields = { pf.len, pf.v, pf.type, pf.seq, pf.ref, pf.ts, pf.code, pf.json }

local ef_too_big = ProtoExpert.new("dhoni.too_big", "Invalid frame length (0 or above 64 KB)",
                                   expert.group.MALFORMED, expert.severity.ERROR)
local ef_bad_json = ProtoExpert.new("dhoni.bad_json", "Body is not a JSON object with a \"type\"",
                                    expert.group.MALFORMED, expert.severity.WARN)
dhoni.experts = { ef_too_big, ef_bad_json }

dhoni.prefs.port = Pref.uint("TCP port", 5050, "TCP port of the game server (default 5050)")
dhoni.prefs.heuristic = Pref.bool("Detect on any TCP port", true,
                                  "Recognise the protocol by its first bytes on any port")
dhoni.prefs.json_tree = Pref.bool("Show full JSON tree", true,
                                  "Also decode the body with Wireshark's built-in JSON dissector")

local ok_json, json_dissector = pcall(Dissector.get, "json")
if not ok_json then json_dissector = nil end

-------------------------------------------------------------------------------
-- A tiny JSON scanner (no full parser needed): it finds the scalar values of
-- top-level keys and of keys inside "data", with their byte positions so the
-- matching bytes are highlighted when a field is clicked.
-------------------------------------------------------------------------------
local function skip_ws(s, i)
    local _, e = s:find("^[ \t\r\n]*", i)
    return e + 1
end

local function scan_string(s, i)          -- s[i] == '"'  ->  index of the closing quote
    local j = i + 1
    while true do
        local k = s:find('["\\]', j)
        if not k then return nil end
        if s:byte(k) == 92 then j = k + 2 else return k end
    end
end

local function scan_value(s, i)           -- index of the last byte of the value at i
    local c = s:sub(i, i)
    if c == '"' then return scan_string(s, i) end
    if c == "{" or c == "[" then
        local depth, j = 0, i
        while j <= #s do
            local k = s:find('[%[%]{}"]', j)
            if not k then return nil end
            local ch = s:sub(k, k)
            if ch == '"' then
                k = scan_string(s, k)
                if not k then return nil end
            elseif ch == "{" or ch == "[" then
                depth = depth + 1
            else
                depth = depth - 1
                if depth == 0 then return k end
            end
            j = k + 1
        end
        return nil
    end
    local _, e = s:find("^[^,}%]%s]+", i)  -- number, true, false, null
    return e
end

local function scan_object(s, i, out, prefix, levels)
    -- s[i] == '{'. Fills out[prefix..key] = {s=first, e=last, raw=text}. Returns index of '}'.
    local j = skip_ws(s, i + 1)
    if s:sub(j, j) == "}" then return j end
    while j <= #s do
        if s:sub(j, j) ~= '"' then return nil end
        local ke = scan_string(s, j)
        if not ke then return nil end
        local key = s:sub(j + 1, ke - 1)
        j = skip_ws(s, ke + 1)
        if s:sub(j, j) ~= ":" then return nil end
        j = skip_ws(s, j + 1)
        local ve
        if s:sub(j, j) == "{" and levels > 1 then
            ve = scan_object(s, j, out, prefix .. key .. ".", levels - 1)
        else
            ve = scan_value(s, j)
        end
        if not ve then return nil end
        out[prefix .. key] = { s = j, e = ve, raw = s:sub(j, ve) }
        j = skip_ws(s, ve + 1)
        local c = s:sub(j, j)
        if c == "}" then return j end
        if c ~= "," then return nil end
        j = skip_ws(s, j + 1)
    end
    return nil
end

local function unquote(raw)               -- JSON string literal -> Lua (UTF-8) string
    if raw:sub(1, 1) ~= '"' then return raw end
    local s = raw:sub(2, -2)
    s = s:gsub("\\u(%x%x%x%x)", function(h)
        if utf8 then return utf8.char(tonumber(h, 16)) end
        return "?"
    end)
    local map = { n = "\n", t = "\t", r = "\r", b = "\b", f = "\f" }
    return (s:gsub("\\(.)", function(c) return map[c] or c end))
end

local function as_uint(field)
    if field and field.raw:match("^%d+$") then return tonumber(field.raw) end
    return nil
end

-------------------------------------------------------------------------------
-- Framing callbacks for dissect_tcp_pdus
-------------------------------------------------------------------------------
local info_parts = {}                     -- Info text of every frame in the current packet

local function get_pdu_len(tvb, pinfo, offset)
    local body = tvb(offset, HEADER_LEN):uint()
    if body == 0 or body > MAX_FRAME then
        return tvb:len() - offset          -- garbage: swallow the rest, do not wait for 4 GB
    end
    return HEADER_LEN + body
end

local function dissect_frame(tvb, pinfo, tree)
    local body_len = tvb(0, HEADER_LEN):uint()
    local item = tree:add(dhoni, tvb(), "Dhoni game frame")
    local len_item = item:add(pf.len, tvb(0, HEADER_LEN))
    if body_len == 0 or body_len > MAX_FRAME or tvb:len() < HEADER_LEN + body_len then
        len_item:add_proto_expert_info(ef_too_big)
        info_parts[#info_parts + 1] = "[bad frame length]"
        pinfo.cols.info:set(table.concat(info_parts, ", "))
        return tvb:len()
    end
    local body_range = tvb(HEADER_LEN, body_len)
    local body = body_range:raw()
    local f = {}
    local parsed = body:sub(1, 1) == "{" and scan_object(body, 1, f, "", 2)

    local function range_of(field)        -- bytes of a value inside this frame
        return tvb(HEADER_LEN + field.s - 1, field.e - field.s + 1)
    end

    local mtype = f.type and unquote(f.type.raw) or nil
    local seq, ref, v = as_uint(f.seq), as_uint(f.ref), as_uint(f.v)
    if v then item:add(pf.v, range_of(f.v), v) end
    if mtype then item:add(pf.type, range_of(f.type), mtype) end
    if seq then item:add(pf.seq, range_of(f.seq), seq) end
    if ref then item:add(pf.ref, range_of(f.ref), ref) end
    if f.ts and tonumber(f.ts.raw) then item:add(pf.ts, range_of(f.ts), tonumber(f.ts.raw)) end
    local code = f["data.code"] and unquote(f["data.code"].raw) or nil
    if code then item:add(pf.code, range_of(f["data.code"]), code) end
    item:add(pf.json, body_range, body)
    if not parsed or not mtype then item:add_proto_expert_info(ef_bad_json) end

    if json_dissector and dhoni.prefs.json_tree then
        pcall(function() json_dissector:call(body_range:tvb(), pinfo, item) end)
    end

    -- Info column: "ROLL #7", "OK #8 ref=#7", "ERROR #9 ref=#8 NOT_YOUR_TURN", "HELLO #1 রহিম"
    local text = (mtype or "?") .. " #" .. tostring(seq or "?")
    if ref then text = text .. " ref=#" .. ref end
    if code then text = text .. " " .. code end
    if mtype == "HELLO" and f["data.name"] then text = text .. " " .. unquote(f["data.name"].raw) end
    item:append_text(": " .. text .. " (" .. body_len .. " B)")
    info_parts[#info_parts + 1] = text
    pinfo.cols.protocol:set("DHONI")       -- set again: the JSON dissector renames it
    pinfo.cols.info:set(table.concat(info_parts, ", "))
    return HEADER_LEN + body_len
end

function dhoni.dissector(tvb, pinfo, tree)
    if tvb:len() == 0 then return 0 end
    if tvb:len() >= HEADER_LEN then        -- cheap sanity check on the first length prefix
        local first = tvb(0, HEADER_LEN):uint()
        if first == 0 or first > MAX_FRAME then return 0 end
    end
    info_parts = {}
    pinfo.cols.protocol:set("DHONI")
    dissect_tcp_pdus(tvb, tree, HEADER_LEN, get_pdu_len, dissect_frame, true)
    return tvb:len()
end

-------------------------------------------------------------------------------
-- Registration: a TCP port (preference) plus an optional heuristic for any port
-------------------------------------------------------------------------------
local tcp_ports = DissectorTable.get("tcp.port")
local current_port = 0

local function use_port(p)
    if current_port ~= 0 then tcp_ports:remove(current_port, dhoni) end
    if p ~= 0 then tcp_ports:add(p, dhoni) end
    current_port = p
end

function dhoni.prefs_changed()
    if dhoni.prefs.port ~= current_port then use_port(dhoni.prefs.port) end
end

use_port(dhoni.prefs.port)

local function heuristic(tvb, pinfo, tree)
    if not dhoni.prefs.heuristic or tvb:len() < HEADER_LEN + 5 then return false end
    local body = tvb(0, HEADER_LEN):uint()
    if body == 0 or body > MAX_FRAME then return false end
    if tvb(HEADER_LEN, 5):string() ~= '{"v":' then return false end   -- common.encode_frame output
    pinfo.conversation = dhoni             -- the rest of this TCP connection is ours too
    dhoni.dissector(tvb, pinfo, tree)
    return true
end

dhoni:register_heuristic("tcp", heuristic)
