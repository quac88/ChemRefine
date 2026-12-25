"""Run the actual remote scheduler controls against isolated, offline transports."""

from __future__ import annotations

import json

from test_gui_assets import _run_component_in_node

_APP = """
    const b = builder(), calls = [], prompts = [];
    const target = {name:"Ganymede2",kind:"cluster",host:"g2",max_cores:4,max_gpus:null};
    b.page = "compute";
    b.desktopMode = true;
    b.workerCatalog={core:{count:28,mib:124},pyscf:{count:39,mib:169}};
    b.schema = {chemrefine_version:"2.0.0.dev3",engines:{
        first:{backend_extras:["calc","training"]},second:{backend_extras:["training"]}}};
    b.compute.targets = [target];
    let allow = false;
    window.confirm = message => { prompts.push(message); return allow; };
    const deferred = () => {
        let resolve;
        const promise = new Promise(r => resolve=r);
        return {promise,resolve};
    };
    const ready = {ready:true, partitions:["gpu-preempt","cpu-preempt"], message:"Ready"};
    const plan = {approval:"sample-approval",files:["input.yaml"]};
    const job = {profile:"Ganymede2",run_id:"r1",job_id:"700",state:"queued"};
    const send = data => console.log(JSON.stringify(data));
"""


def _run(body: str) -> dict:
    """Collect a single summary. Never forward the test requests to a server."""
    script = "(async () => {\n" + _APP + body + "\n})()"
    result = json.loads(_run_component_in_node(script))
    assert isinstance(result, dict)
    return result


def test_g2_preset_registers_a_scheduler_only_target():
    result = _run("""
      b.compute.targets = [];
      b.api=async(method,url,data)=>{
        calls.push([method,url,data]);
        return method==="GET" ? {aliases:["g2"]} : {targets:[data],services:[],clouds:[]};
      };
      await b.g2Preset();
      const preset = {...b.connection};
      await b.saveConnection();
      const scheduled = b.clusterTargets(), form = b.clusterPayload();
      b.compute.targets.push({name:"old",kind:"ssh",host:"ganymede2.circ.utdallas.edu"},
                             {name:"desk",kind:"ssh",host:"work.example"});
      Object.assign(b.connection,{name:"old",kind:"ssh",host:"g2"});
      await b.saveConnection();
      send({calls,preset,form,scheduled,ssh:b.sshTargets().map(s=>s.name),
            notice:b.compute.message,canRun:b.canSelect(target),aliases:b.sshSetup.aliases});
    """)
    assert result["calls"] == [
        ["GET", "/api/compute/ssh-aliases", None],
        [
            "POST",
            "/api/compute",
            {
                "name": "Ganymede2",
                "kind": "cluster",
                "host": "g2",
                "max_cores": 4,
                "max_gpus": None,
            },
        ],
    ]
    assert result["aliases"] == ["g2"]
    assert result["preset"]["host"] == "g2" and result["preset"]["kind"] == "cluster"
    assert result["form"] == {
        "account": "",
        "name": "Ganymede2",
        "cpus": 4,
        "gpus": 0,
        "minutes": 15,
        "memory_gb": 8,
        "partition": "cpu-preempt",
        "directory": "",
        "python": "~/.local/share/chemrefine/workers/2.0.0.dev3/bin/python",
    }
    assert result["ssh"] == ["desk"] and result["scheduled"] == [result["calls"][1][2]]
    assert not result["canRun"] and "Remote Slurm" in result["notice"]


def test_worker_install_needs_desktop_confirmation_and_never_overwrites_later_choices():
    result = _run("""
      const pending=deferred();
      const installed={name:target.name,python:b.workerPython(),state:"complete"};
      b.privateRequest=async (kind,payload)=>{
        calls.push([kind,payload]);
        return calls.length===1 ? pending.promise : installed;
      };
      b.chooseCluster(target);
      b.setupWorker.extra="calc";
      b.desktopMode=false;await b.installWorker(target);
      b.desktopMode=true;await b.installWorker(target);
      allow=true;
      const first=b.installWorker(target);
      await b.installWorker(target);
      const newer={...target,name:"Other",host:"another",max_cores:2};
      b.chooseCluster(newer);
      Object.assign(b.batch,{python:"/opt/worker/bin/python",partition:"local"});
      pending.resolve(installed);
      await first;
      const selection=b.clusterPayload();
      await b.installWorker(target);
      send({selection,prompts,calls,extras:b.workerExtras(),current:b.clusterPayload(),
            busy:b.setupWorker.busy,message:b.setupWorker.message});
    """)
    assert result["extras"] == ["calc", "training"]
    assert (
        result["calls"]
        == [
            [
                "worker-start",
                {
                    "name": "Ganymede2",
                    "host": "g2",
                    "confirm": True,
                    "extra": "calc",
                    "mode": "online",
                    "timeout_minutes": 60,
                },
            ]
        ]
        * 2
    )
    assert len(result["prompts"]) == 3
    assert all("g2" in prompt and "calc" in prompt for prompt in result["prompts"])
    assert result["selection"]["name"] == "Other" and result["selection"]["cpus"] == 2
    assert result["selection"]["python"] == "/opt/worker/bin/python"
    assert result["selection"]["partition"] == "local"
    assert result["current"]["name"] == "Ganymede2" and not result["busy"]
    assert result["current"]["python"] in result["message"]


def test_scheduler_approval_is_single_use_and_binds_every_parameter():
    result = _run("""
      b.chooseCluster(target);
      const sent=deferred();
      b.batch.directory=" ~/Water study ";
      b.api=async (method,url,payload)=>{
        calls.push([url,payload]);
        return url.endsWith("/check") ? ready : url.endsWith("/plan") ? plan : sent.promise;
      };
      await b.clusterAction("plan");
      await b.clusterAction("launch"); // no check
      await b.clusterAction("check");
      await b.clusterAction("launch"); // no review after check
      await b.clusterAction("plan");
      const saved={...b.batch};
      for(const [key,value] of Object.entries({
        name:"other",python:"/env/bin/python",directory:"/other",account:"other",
        partition:"private",cpus:2,gpus:1,memory:20,minutes:60})){
        b.batch[key]=value;
        await b.clusterAction("launch");
        b.batch[key]=saved[key];
      }
      await b.clusterAction("launch"); // declined
      allow=true;
      const first=b.clusterAction("launch");
      const consumed=!b.batch.plan && b.batch.busy;
      await b.clusterAction("launch"); // duplicate click
      sent.resolve(job); await first;
      await b.clusterAction("launch"); // replay
      send({calls,prompts,consumed,job:b.batch.runs[0],busy:b.batch.busy});
    """)
    assert [c[0] for c in result["calls"]] == [
        "/api/cluster/plan",
        "/api/cluster/check",
        "/api/cluster/plan",
        "/api/cluster/launch",
    ]
    payload = result["calls"][2][1]
    assert payload["directory"] == "~/Water study"
    assert result["calls"][1][1] == {"name": "Ganymede2", "python": payload["python"]}
    assert result["calls"][3][1] == {**payload, "approve": "sample-approval"}
    assert len(result["prompts"]) == 2
    assert result["consumed"] and not result["busy"] and result["job"]["job_id"] == "700"


def test_stale_checks_reviews_and_missing_workers_cannot_authorize_submission():
    result = _run("""
      b.chooseCluster(target);
      let waiting=deferred();
      b.api=async()=>waiting.promise;
      const oldCheck=b.clusterAction("check");
      b.resetCluster(true);
      waiting.resolve(ready);
      await oldCheck;
      const outdated=b.batch.ready;
      b.batch.directory="/study";
      b.api=async (method,url,body)=>{
        calls.push(url);
        return url.endsWith("/check") ? {...ready, ready:false, message:"Missing worker"} : plan;
      };
      await b.clusterAction("check");
      const unavailable=[b.batch.ready,b.batch.message];
      await b.clusterAction("plan");
      allow=true;await b.clusterAction("launch");
      waiting=deferred();
      b.api=async()=>waiting.promise;
      const late=b.clusterAction("plan");
      b.batch.directory="/changed";
      b.resetCluster();
      waiting.resolve(plan);
      await late;
      send({calls,prompts,unavailable,outdated,plan:b.batch.plan,busy:b.batch.busy});
    """)
    assert result == {
        "calls": ["/api/cluster/check", "/api/cluster/plan"],
        "prompts": [],
        "unavailable": [False, "Missing worker"],
        "outdated": False,
        "plan": None,
        "busy": False,
    }


def test_scheduler_reconnect_cancel_and_collect_use_receipts_not_arbitrary_job_ids():
    result = _run("""
      const other={...job,run_id:"r2",job_id:"701"};
      let cancelled=deferred();
      b.api=async(method,url,payload)=>{
        calls.push([method,url,payload]);
        if(url.endsWith("/runs"))return {runs:[job,other]};
        if(url.endsWith("/cancel"))return cancelled.promise;
        return {...other,state:"complete",result_sha256:"digest",results:"~/result"};
      };
      await b.clusterAction("runs");
      await b.clusterAction("cancel",{...job,job_id:null});
      await b.clusterAction("cancel",job); // declined
      allow=true;
      const first=b.clusterAction("cancel",job);
      await b.clusterAction("cancel",job);
      cancelled.resolve({...job,state:"cancelled"});
      await first;
      b.batch.name="unrelated";
      await b.clusterAction("recover",other);
      b.page="builder";await b.clusterAction("check");
      send({calls,prompts,runs:b.batch.runs.map(r=>[r.run_id,r.state,r.results])});
    """)
    assert result["calls"] == [
        ["GET", "/api/cluster/runs", None],
        ["POST", "/api/cluster/cancel", {"run_id": "r1", "confirm": True}],
        ["POST", "/api/cluster/recover", {"run_id": "r2"}],
    ]
    assert len(result["prompts"]) == 2 and all("700" in text for text in result["prompts"])
    assert result["runs"] == [["r2", "complete", "~/result"], ["r1", "cancelled", None]]


def test_worker_progress_is_live_and_lost_replies_do_not_reinstall():
    result = _run("""
    b.chooseCluster(target);
    const w=b.setupWorker;
    w.extra="pyscf"; w.minutes=0; allow=true;
    await b.installWorker(target);
    w.minutes=90;
    const running={name:target.name,state:"running",message:"Verifying",attempt:"test",elapsed:65,
        events:[{seconds:65,stage:"received",message:"Checking 3",current:3,total:4}]};
    let live;
    b.privateRequest=async(route,payload)=>{
      calls.push([route,payload]);
      if(route==="worker-start") return running;
      live=[b.workerTime(),b.workerProgress(),b.workerLog(),w.busy];
      b.flash="Connection lost";
      return null;
    };
    await b.installWorker(target);
    const lost=[w.disconnected,w.message,w.busy];
    b.privateRequest=async(route,payload)=>{
      calls.push([route,payload]);
      return {...running,state:"failed",message:"Remote timeout"};
    };
    await b.latestWorker();
    w.source="offline"; w.extra="training"; await b.installWorker(target);
    send({calls,live,lost,status:w.message,extra:b.workerOfflineSupported(),prompts});
    """)
    assert result["live"] == ["1m 5s", 75, "65s  Checking 3", True]
    assert result["calls"] == [
        [
            "worker-start",
            {
                "name": "Ganymede2",
                "host": "g2",
                "extra": "pyscf",
                "confirm": True,
                "timeout_minutes": 90,
                "mode": "offline",
            },
        ],
        ["worker-status", {"attempt": "test"}],
        ["worker-status", {"attempt": ""}],
    ]
    assert result["lost"][0] and "Check" in result["lost"][1] and not result["lost"][2]
    assert result["status"] == "Remote timeout" and not result["extra"]
    assert len(result["prompts"]) == 1 and "offline" in result["prompts"][0]


def test_native_water_setup_approval_and_live_receipt_collection():
    result = _run("""
      global.setTimeout=callback=>{global.pending=callback;return 7;};
      global.clearTimeout=()=>{global.pending=null;};
      b.waterReference={title:"Water example"};
      b.chooseCluster(target);
      await b.slurmShortcut("water");
      const d=b.slurm, selection=b.slurmSelection();
      const state={...job,job_id:"123",result_sha256:"",workflows:1};
      b.privateRequest=async(route,body)=>{
        calls.push([route,body]);
        if(body.action==="review")return {action:"review",plan:{
          ...body.selection.job,run_id:"a",profile:"Ganymede2",repeat:true,partitions:["cpu-preempt"]}};
        if(body.action==="submit")return {action:"submit",job:state};
        if(body.action==="collect")return {action:"collect",job:{
          ...state,state:"complete",result_sha256:"checked"}};
        if(body.action==="report")return {action:"report",report:{
          job_id:"123",run_id:state.run_id,workflow_index:0,water:true,agrees:true}};
        if(body.action==="save")return {action:"save",saved:"exported"};
        if(body.action==="send")return {action:"send",sent:"handed off"};
        throw new Error("unexpected operation");
      };
      await b.slurmReview();
      allow=true;
      await b.slurmSubmit();
      const before=calls.length;
      d.repeat=true;
      b.batch.minutes=20;
      await b.slurmSubmit();
      const edited=calls.length;
      b.batch.minutes=15;
      allow=false;await b.slurmSubmit();
      const declined=calls.length;
      allow=true;
      await b.slurmSubmit();await b.slurmSubmit();
      const live=[d.job.job_id,d.watch,!!global.pending];
      global.pending();
      await new Promise(resolve=>setImmediate(resolve));
      const verified=d.report;
      b.openBrowse=async({onPick})=>onPick("/picked");
      await b.slurmSave();
      const saved=d.saved;
      b.compute.targets.push({name:"studio",kind:"ssh",host:"study"});
      d.destination="studio";
      allow=false;await b.slurmSend();
      allow=true;await b.slurmSend();
      send({selection,before,edited,declined,calls,live,verified,saved,sent:d.saved,final:d.watch,prompts});
    """)
    assert result["selection"]["water"] and result["selection"]["scratch"]
    assert result["selection"]["job"]["cpus"] == 4 and result["selection"]["job"]["gpus"] == 0
    assert result["before"] == result["edited"] == result["declined"] == 1
    assert [c[1]["action"] for c in result["calls"]] == [
        "review",
        "submit",
        "collect",
        "report",
        "save",
        "send",
    ]
    assert result["calls"][1][1] == {
        "action": "submit",
        "run_id": "a",
        "repeat": True,
        "confirm": True,
    }
    assert result["live"] == ["123", "r1", True] and not result["final"]
    assert result["verified"]["agrees"]
    assert "exported" in result["saved"] and "handed off" in result["sent"]
    assert "preserves" in result["prompts"][0] and "study" in result["prompts"][-1]


def test_desktop_lost_status_stops_polling_and_preserves_one_submit():
    result = _run("""
      b.chooseCluster(target);
      await b.slurmShortcut("water");
      b.privateRequest=async(route,body)=>{
        calls.push(body.action);
        if(body.action==="review")return {action:"review",plan:{run_id:"x",repeat:false}};
        if(body.action==="submit")return {action:"submit",operation:"ticket",busy:true};
        return null;
      };
      global.setTimeout=callback=>{callback();return 1};
      allow=true;
      await b.slurmReview();await b.slurmSubmit();await b.slurmSubmit();
      const lost=b.slurm.error;
      b.privateRequest=async()=>({action:"submit",job:{...job,state:"unknown"}});
      await b.slurmTask({action:"status",operation:""});
      send({calls,lost,watch:b.slurm.watch,job:b.slurm.job});
    """)
    assert result["calls"] == ["review", "submit", "status"]
    assert "Do not submit again" in result["lost"]
    assert result["job"]["state"] == "unknown" and not result["watch"]
