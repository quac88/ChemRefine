"""The desktop builder presents, edits and checks scientific workflows by role."""

from __future__ import annotations

import json

from test_gui_assets import _run_component_in_node

from chemrefine import role_bridge, roles


def _exercise(script):
    """Use the production catalog in the same browser component as the app."""
    schema = json.dumps(roles.catalog())
    return json.loads(
        _run_component_in_node(
            """
            (async () => {
              const b = builder();
              window.confirm = () => true;
              b.schema.roles = """
            + schema
            + """;
              b.syncYaml = () => {};
              const add = (code) => {
                b.browseRoles();
                b.chooseRole(code);
                return b.selectedRole().id;
              };
              const bind = (id, engine) => {
                const n = b.roleNodes().find(row => row.id === id);
                const idx = b.roleChoices(n).findIndex(row => row.engine === engine);
                if (idx < 0) throw Error("missing binding for " + n.role);
                b.bindRole(id, String(idx));
              };
              """
            + script
            + "\n})();"
        )
    )


def test_every_role_can_be_selected_and_inspected_without_inventing_jobs():
    payload = _exercise("""
        const all = b.matchedRoles();
        const kinds = b.roleKinds();
        for (const entry of all) {
          add(entry.id);
          if (!b.roleInfo(entry.id)) throw Error("unreadable role");
          for (const side of ["inputs", "outputs"]) {
            for (const id of b.rolePorts(entry.id, side)) {
              if (!b.recordInfo(id)?.fields?.length) throw Error("missing field definitions");
            }
          }
        }
        b.scientific.query = "T58";
        const exact=b.matchedRoles().map(row=>row.id);
        b.scientific.query = "D04";
        const sources=b.matchedRoles().map(row=>row.id);
        b.browseRoles("", b.roleNodes()[0].id);
        const following=b.matchedRoles().map(row=>row.id);
        const cases=b.roleCases("T05");
        console.log(JSON.stringify({
          count:b.roleNodes().length, steps:b.cfg.steps, kinds, exact, sources, following,
          example:cases[0].reason, role:b.roleInfo("T58").name, mode:b.roleMode("T58")
        }));
    """)
    assert payload["count"] == 61 and payload["steps"] == []
    assert payload["exact"] == ["T58"]
    assert {"T05", "T08", "T09"} <= set(payload["sources"])
    assert "T02" in payload["following"]
    assert payload["example"] and "mapped" in payload["role"]
    assert payload["mode"] == "Local review" and "Calculation" in payload["kinds"]


def test_real_step_bindings_connections_and_attachments_roundtrip_through_compiler():
    config = _exercise("""
        const first = add("T05"); bind(first, "pyscf");
        b.cfg.steps[0].options={method:"dft",xc:"pbe",basis:"def2-svp"};
        const second = add("T08"); bind(second, "mlip");
        const selection = add("T28");
        b.attachRole(selection, "2");
        b.editRoleSetting(selection, b.roleSettings(b.selectedRole())[0], "3");
        b.wireRole(second,"D01",first);
        b.wireRole(first,"D01",second);
        b.wireRole(second,"D40",first);
        b.moveRole(second, -1);
        if (!b.flash.includes("source")) throw Error("invalid order accepted");
        console.log(JSON.stringify(b.cfg));
    """)
    plan = config["role_plan"]
    assert [(row["role"], row["step"]) for row in plan["nodes"]] == [
        ("T05", 1),
        ("T08", 2),
        ("T28", 2),
    ]
    assert plan["links"] == [
        {"source": plan["nodes"][0]["id"], "target": plan["nodes"][1]["id"], "record": "D01"}
    ]
    result = role_bridge.preview(config, compile_steps=True)
    assert result["ready"]
    assert result["config"]["steps"][1]["sample"] == {"method": "min", "count": 3}
    assert result["config"]["role_plan"] == plan


def test_existing_settings_are_read_by_value_and_explicit_edits_can_be_undone():
    original = {
        "steps": [
            {
                "step": 1,
                "engine": "pyscf",
                "operation": "sp",
                "template": "original.py",
                "sample": {"method": "min", "count": 5},
                "options": {"method": "hf", "basis": "cc-pvdz"},
            }
        ],
    }
    report = role_bridge.preview(original)
    payload = _exercise(
        "b.cfg="
        + json.dumps(original)
        + "; b.scientific.inferred="
        + json.dumps(report["plan"])
        + ";"
        + """
        const node=b.roleNodes().find(n=>n.role==="T28");
        const setting=b.roleSettings(node)[0];
        const inferred=b.cfg.role_plan===undefined;
        b.editRoleSetting(node.id,setting,"4");
        const changed=b.cfg;
        b.undoPlan();
        const restored=b.cfg;
        b.scientific.inferred=changed.role_plan;
        b.selectRole(node.id);
        b.removeRole(node.id);
        const afterRemoval=b.roleNodes().length;
        b.cfg.extra="keep"; b.undoPlan();
        console.log(JSON.stringify({value:setting.value,inferred,changed,restored,afterRemoval,
                                    otherEdit:b.cfg.extra}));
        """,
    )
    assert payload["inferred"] and payload["value"] == 5
    assert payload["restored"] == original
    assert payload["changed"]["steps"][0]["sample"]["count"] == 4
    assert role_bridge.preview(payload["changed"])["ready"]
    assert payload["afterRemoval"] == 1 and payload["otherEdit"] == "keep"


def test_roles_reorder_only_their_steps_and_disconnect_on_removal():
    payload = _exercise("""
        const first=add("T05"); bind(first,"pyscf");
        const attached=add("T28"); b.attachRole(attached,"1");
        const other=add("T08"); bind(other,"mlip");
        b.moveRole(other,-1); b.moveRole(other,-1);
        const before=b.cfg;
        b.wireRole(first,"D01",other);
        window.confirm=()=>false;
        b.removeRole(first);
        const cancelled=b.cfg.role_plan.nodes.length;
        window.confirm=()=>true;
        b.removeRole(first);
        console.log(JSON.stringify({before,after:b.cfg,cancelled}));
    """)
    assert [s["engine"] for s in payload["before"]["steps"]] == ["mlip", "pyscf"]
    assert [n["step"] for n in payload["before"]["role_plan"]["nodes"]] == [1, 2, 2]
    assert payload["cancelled"] == 3
    assert payload["after"]["role_plan"]["links"] == []
    assert "step" not in payload["after"]["role_plan"]["nodes"][-1]
    assert len(payload["after"]["steps"]) == 1


def test_role_evidence_is_bound_to_the_right_node_and_invalidated_downstream():
    source = next(
        (a["id"], b["id"], out["record"])
        for a in roles.catalog()["roles"]
        if a["mode"] == "review"
        for b in roles.catalog()["roles"]
        if a != b and b["mode"] == "review"
        for out in a["outputs"]
        if out["record"] in [p["record"] for p in b["inputs"]]
    )
    result = _exercise(
        f"const [one,two,record]={json.dumps(source)};"
        + """
        const a=add(one);
        const b2=add(two);
        b.wireRole(b2,record,a);
        const mock={role:one,revision:"v1",settings:{value:1},outputs:{[record]:{x:1}}};
        const stale=b.writeRoleEvidence(b2,mock,{});
        b.writeRoleEvidence(a,mock,{});
        const data=b.roleInputs(b.roleNodes().find(node=>node.id===b2));
        b.writeRoleEvidence(b2,{...mock,role:two},data);
        const before=b.cfg;
        b.writeRoleEvidence(a,{...mock,revision:"v2",outputs:{[record]:{x:2}}},{});
        const current=b.roleNodes().find(node=>node.id===b2);
        const fresh=b.roleInputs(current);
        fresh[record].x=88;
        console.log(JSON.stringify([stale,before.role_plan.nodes[1].inputs[record].x,
             !!current.evidence,b.roleInputs(current)[record].x,current.settings.value]));
    """
    )
    assert result == [False, 1, False, 2, 1]


def test_late_compiler_response_cannot_replace_a_newer_edit_or_authorize_a_run():
    result = _exercise("""
        const id=add("T05"); bind(id,"pyscf");
        let finish;
        b.api=()=>new Promise(resolve=>finish=resolve);
        const pending=b.reviewRoles(true);
        b.cfg.input="new.xyz";
        finish({ready:true,config:{steps:[],input:"old.xyz"}});
        await pending;
        const blocked=b.roleRunBlocked();
        b.api=async()=>({ready:true,plan:b.cfg.role_plan,config:{...b.cfg,charge:2}});
        await b.reviewRoles(true);
        const edited=b.cfg;
        b.undoPlan();
        const duplicate=b.cfg;
        duplicate.role_plan.nodes.push({...duplicate.role_plan.nodes[0]});
        const malformed=b.activeRolePlan();
        console.log(JSON.stringify({blocked,edited,malformed}));
    """)
    assert result["edited"]["input"] == "new.xyz"
    assert result["edited"]["charge"] == 2
    assert result["blocked"] and result["malformed"] is None
