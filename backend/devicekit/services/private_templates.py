"""Compile a local copy into a private recipe. Never copy arbitrary editor data."""
import copy
import math

from devicekit.services.screen_actions import RESOURCE, action_row
from devicekit.services import app_accounts, approval_action, feed_connections, portable_logic, template_children
from devicekit.services.template_catalog import validate_manual_graph
from devicekit.services.template_steps import CHANNEL, SLUG

SECRET = portable_logic.SENSITIVE


def portable(s, client, doc, name, *, check_reference=None, child_reference=None):
    graph = doc.get("graph")
    validate_manual_graph(graph)
    nodes = graph["nodes"] if graph else doc["steps"]
    if not 1 <= len(nodes) <= 64:
        raise ValueError("Save between 1 and 64 steps.")
    specs = client.get_step_types()
    fields, steps, ids, ports = {}, [], {}, {}
    child_keys, requirements = {}, {}
    shared_feeds = {}
    branching = bool(graph and any(node["type"] in portable_logic.TYPES for node in nodes))
    for i, node in enumerate(nodes, 1):
        type_ = node["type"]
        kind = type_.removeprefix("dk.") if graph else type_
        cfg = node.get("config") or {}
        out = {}
        step = {"id": f"s{i}", "type": type_, "config": out}
        steps.append(step)
        if graph:
            after = node.get("runAfter") or "on-success"
            if node.get("retry") or node.get("disabled") or (after != "on-success" and (type_, after) != ("merge", "always")):
                raise ValueError("This graph has unsupported execution options.")
            if after == "always":
                step["runAfter"] = after
            ids[node["id"]] = step["id"]
            step["position"] = {"x": (i-1)*260, "y": 80}
            if type_ in portable_logic.TYPES:
                step["config"], ports[node["id"]] = portable_logic.compile_node(
                    type_, cfg, i, fields, importing=check_reference is not None)
                continue
            if type_ == "manual-trigger" and not cfg:
                continue
            if type_ == "call-flow":
                # Tramo writes "{}" when the optional inputs editor has its default value.
                if (set(cfg) - {"flowId", "inputs", "device_id"} or not isinstance(cfg.get("flowId"), str)
                        or not cfg["flowId"].strip() or cfg.get("inputs") not in (None, "{}", {})
                        or cfg.get("device_id") not in (None, "")):
                    raise ValueError("A reusable child call must use its installed inputs and inherited phone.")
                local = cfg["flowId"].strip()
                if local not in child_keys:
                    role = f"child-{len(child_keys)+1}"
                    child_keys[local] = role
                    if child_reference:
                        requirements[role] = child_reference(local)
                    else:
                        child = template_children.local_copy(s, doc["workspace_id"], local)
                        requirements[role] = template_children.pin(child)["package"]
                out["flowId"] = child_keys[local]
                continue
            if not type_.startswith("dk."):
                raise ValueError("This node has no portable template definition.")
        if kind not in specs or SECRET.search(kind):
            raise ValueError("Unsupported or sensitive step.")
        schema = specs[kind].get("config") or {}
        if graph and "critical" in cfg:
            if type(cfg["critical"]) is not bool:
                raise ValueError("Invalid critical flag.")
            out["critical"] = cfg["critical"]
        keys = set(cfg) - ({"critical"} if graph else set())
        if kind == "tap_by_resource_id" and "selector_version" in keys:
            from devicekit.mixins.automation import STEP_TYPES
            resource, version = cfg.get("resource_id"), cfg["selector_version"]
            if (keys != {"resource_id","selector_version"} or not isinstance(resource,str) or not RESOURCE.fullmatch(resource)
                    or type(version) is not int or not 0 <= version < 2**63
                    or client.step_type_registry().get(kind) is not STEP_TYPES[kind]):
                raise ValueError("A recorded tap needs one Android resource ID, its exact app version and the built-in tap handler.")
            out.update(resource_id=resource, selector_version=version)
            continue
        if kind in feed_connections.ACTIONS:
            keys.discard("source_revision")
        if kind == approval_action.ACTION:
            keys.discard("target_revision")
            mode = cfg.get("context_mode", "none")
            if mode == "digest":
                if (not graph or cfg.get("item_source") != approval_action.SOURCE_FIELD
                        or cfg.get("item_digest") != approval_action.DIGEST_FIELD):
                    raise ValueError("A portable proposal must take the saved digest from the preceding graph step.")
                out.update(item_source=approval_action.SOURCE_FIELD, item_digest=approval_action.DIGEST_FIELD)
            elif mode != "none" or cfg.get("item_source") or cfg.get("item_digest"):
                raise ValueError("Choose a saved digest input or a proposal without an attached item.")
            out["context_mode"] = mode
            keys -= {"context_mode", "item_digest", "item_source"}
        if keys - set(schema) or any(SECRET.search(k) for k in keys):
            raise ValueError(f"Step {i} contains unclassified or sensitive fields.")
        if kind == "screen_check":
            ref = cfg.get("action_id")
            out["action_id"] = check_reference(ref) if check_reference else action_row(s, ref, doc["workspace_id"]).id
            continue
        if kind == CHANNEL:
            if cfg.get("dry_run") != "yes" or cfg.get("text"):
                raise ValueError("Only feed-based channel rehearsals with dry_run=yes can be reused.")
            out["dry_run"] = "yes"
            keys = {"channel", "post_key"}
            if cfg.get("post_key") == "piezas":
                out["post_key"] = "piezas"
                keys.remove("post_key")
        elif kind == "wait" and type(cfg.get("delay")) is int and 1 <= cfg["delay"] <= 60000:
            out["delay"] = cfg["delay"]
            keys.discard("delay")
        elif kind == "wait_for_approval" and type(cfg.get("expires_minutes")) is int and 1 <= cfg["expires_minutes"] <= 60:
            out["expires_minutes"] = cfg["expires_minutes"]
            keys.discard("expires_minutes")
        for key in sorted(keys | {k for k, v in schema.items() if v.get("required") and k not in out}):
            field = schema[key]
            if (SECRET.search(key) or field.get("type") not in ("text", "number", "select", "textarea")
                    or isinstance(cfg.get(key), (dict, list)) or "{{" in str(cfg.get(key))):
                raise ValueError(f"Step {i} cannot be safely converted into local inputs.")
            path = f"{i}.{key}"
            feed_input = kind in feed_connections.ACTIONS and key == "source_id"
            if branching and feed_input and isinstance(cfg.get(key), str) and cfg[key]:
                path = shared_feeds.setdefault(cfg[key], path)
            out[key] = {"$input": path}
            previous_type = fields.get(path, {}).get("type")
            fields[path] = {"type": field.get("type"), "required": bool(field.get("required") or key == "post_key")}
            if feed_input:
                fields[path]["type"] = "feed"
                if kind == "collect_reader_reminders" or previous_type == "reader-reminder-source":
                    fields[path]["type"] = "reader-reminder-source"
            if kind in ("check_paired_agent", "check_agent_reader_item") and key == "link_id":
                fields[path]["type"] = "agent-screen"
            if kind == "check_agent_reader_item" and key == "account_id":
                fields[path]["type"] = "reader-account"
            if kind == approval_action.ACTION and key == "workflow_id":
                fields[path]["type"] = "workflow"
            if field.get("type") == "select":
                fields[path]["options"] = [x.get("value") if isinstance(x, dict) else x
                                           for x in field.get("options", [])]
    flow = None
    if graph:
        merge_nodes = {node["id"] for node in nodes if node["type"] == "merge"}
        edges = []
        for i, edge in enumerate(graph["edges"]):
            src, dst = edge["source"], edge["target"]
            handle = edge.get("sourceHandle") or "out"
            mapped = ports.get(src, {"out": "out"}).get(handle)
            if not mapped or (dst not in merge_nodes and edge.get("targetHandle") not in ("in", None)):
                raise ValueError("Choose a declared output and a supported input port.")
            link = {"id": f"e{i}", "source": ids[src], "target": ids[dst]}
            if mapped != "out":
                link["sourceHandle"] = mapped
            edges.append(link)
        flow = {"version": 1, "nodes": steps, "edges": edges, "meta": {}}
        validate_manual_graph(flow)
    recipe = {"name": name, "inputs": fields, "steps": [] if graph else steps, "graph": flow}
    role = app_accounts.portable_role(doc)
    if role:
        recipe["account_role"] = role
    if requirements:
        recipe["children"] = requirements
    return recipe


def materialize(s, client, entry, workspace, values, *, child_bindings=None):
    fields = entry["inputs"]
    if not isinstance(values, dict) or values.keys() - fields.keys():
        raise ValueError("Unexpected input.")
    doc = {key: copy.deepcopy(entry[key]) for key in ("name", "steps", "graph")}
    if entry.get("account_role"):
        doc["account_role"] = app_accounts.portable_role(entry)
    doc.update(description="", tags=[])
    specs = client.get_step_types()
    for step in (doc["graph"] or {}).get("nodes", doc["steps"]):
        kind = step["type"].removeprefix("dk.")
        if doc["graph"] and step["type"] in portable_logic.TYPES:
            step["config"] = portable_logic.bind_text(step["config"], values)
            continue
        if kind == "manual-trigger":
            continue
        if kind == "call-flow":
            role = step["config"]["flowId"]
            if not child_bindings or role not in child_bindings:
                raise ValueError("Bind the required child package before installing.")
            step["config"]["flowId"] = child_bindings[role]["workflow"]
            continue
        if kind not in specs:
            raise ValueError(f"Step {kind} is unavailable. Enable its extension.")
        cfg = step["config"]
        for key, value in list(cfg.items()):
            if not isinstance(value, dict):
                continue
            path = value["$input"]
            field = fields[path]
            v = values.get(path)
            if v is None or v == "":
                if field["required"]:
                    raise ValueError(f"Enter {path}.")
                del cfg[key]
                continue
            if field["type"] == "number":
                if type(v) not in (int, float) or abs(v) > 10**9 or not math.isfinite(v):
                    raise ValueError(f"Expected a finite number for {path}.")
            elif not isinstance(v, str) or len(v) > 512 or "{{" in v:
                raise ValueError(f"Expected literal text for {path}.")
            if "options" in field and v not in field["options"]:
                raise ValueError(f"Invalid selection for {path}.")
            cfg[key] = v
        if kind == "screen_check":
            action_row(s, cfg["action_id"], workspace)
        if kind in feed_connections.ACTIONS:
            cfg["source_revision"] = feed_connections.binding(s, workspace, cfg["source_id"],
                "reader-reminders" if kind == "collect_reader_reminders" else None)
        if kind in ("check_paired_agent","check_agent_reader_item"):
            from devicekit.services import agent_screens, run_reviews
            scope = run_reviews.owner_scope(workspace)
            link, _ = agent_screens.binding(s, scope, cfg["link_id"])
            if kind == "check_agent_reader_item":
                app_accounts.linked_account(s, scope, link, cfg.get("account_id"))
        if kind == approval_action.ACTION:
            cfg["target_revision"] = approval_action.binding(s, client, workspace, cfg["workflow_id"])
        if kind == CHANNEL:
            settings = client.get_extension_config_raw("devicekit-whatsapp")
            if not settings.get("feed_url") or not (cfg.get("channel") or settings.get("channel_name")):
                raise ValueError("Set a feed and channel in WhatsApp settings or bind a channel here.")
            if not SLUG.fullmatch(cfg["post_key"]):
                raise ValueError("Choose a literal feed key.")
        if kind == "wait" and not 1 <= cfg.get("delay", 0) <= 60000:
            raise ValueError("Use a delay between 1 and 60000 ms.")
    return doc
