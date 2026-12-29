import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "prod"))
from dry_sys.store import DiaryStore, _cabinet_crate


@pytest.mark.parametrize("old_date,converted_date", [
    ("2026-12-20", "2026-12-27"),
    ("2026-12-27", "2026-12-20"),
])
def test_converted_night_keeps_crate_when_old_night_shares_it(tmp_path, old_date, converted_date):
    s = DiaryStore(tmp_path)
    old = s.ensure_night(old_date)
    converted = s.ensure_night(converted_date)
    shared = _cabinet_crate("dry-shared-old-id")
    for n, crate in ((old, "dry-shared-old-id"), (converted, shared)):
        data = yaml.safe_load((n / "rosedoc.yaml").read_text())
        data["crate"] = crate
        (n / "rosedoc.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
    before = (converted / "rosedoc.yaml").read_bytes()
    private = {str(p): p.read_bytes() for n in (old, converted) for p in (n / "clasped").rglob("*") if p.is_file()}

    DiaryStore(tmp_path)
    assert (converted / "rosedoc.yaml").read_bytes() == before
    new = yaml.safe_load((old / "rosedoc.yaml").read_text())["crate"]
    assert new != shared and new.startswith("crate.")
    DiaryStore(tmp_path)
    assert (converted / "rosedoc.yaml").read_bytes() == before
    assert yaml.safe_load((old / "rosedoc.yaml").read_text())["crate"] == new
    assert private == {str(p): p.read_bytes() for n in (old, converted) for p in (n / "clasped").rglob("*") if p.is_file()}


SCRIPT = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const src=fs.readFileSync(process.argv[1],'utf8');
const listeners={}, sent=[];
const el={value:'saved'};
let saves=0, success=false, loaded=0;
const ctx={
 window:{addEventListener:(n,f)=>(listeners[n]||=[]).push(f)},
 document:{getElementById:id=>id==='entry-textarea'?el:null},
 state:{draft:{id:'a',text:'saved',dirty:false},conflict:null,offline:false,
        nightData:{id:'a'},viewMode:'night',selectedTarget:'a',status:{clasp:'open'}},
 flushOnLeave(){},showToast(){},closeMenus(){},broadcastSideCAB(){},
 activeVolume:()=>null,loadSelectedNight:async()=>{loaded++;},
 loadVolumeNights:async()=>{loaded++;},render(){},scrollRailToTonight(){},scrollShelfToLive(){},
 async flushSave(){saves++;if(success){ctx.state.draft.text=el.value;ctx.state.draft.dirty=false;}return success;}
};
vm.createContext(ctx);
function part(a,b){
 const i=src.indexOf(a),j=src.indexOf(b,i);
 assert(i>=0&&j>i,a);
 return src.slice(i,j);
}
vm.runInContext(part('  function nightKey','  function currentEntryText'),ctx);
vm.runInContext(part('  function hasUnsaved','  function reportDirty'),ctx);
vm.runInContext(part('  async function selectNight','  // ---------- Rendering'),ctx);
vm.runInContext(part('  window.addEventListener("beforeunload"','  document.addEventListener("visibilitychange"'),ctx);
vm.runInContext(src.slice(src.lastIndexOf('  window.addEventListener("message"',src.indexOf('d.t === "query-dirty"')),src.indexOf('  loadAll(false);')),ctx);

function leave(){
 const e={defaultPrevented:false,preventDefault(){this.defaultPrevented=true;}};
 listeners.beforeunload.forEach(f=>f(e));return e.defaultPrevented;
}
function host(){
 sent.length=0;
 listeners.message.forEach(f=>f({data:{desk:'cc.srf',t:'query-dirty',query_id:1},
   source:{postMessage:m=>sent.push(m)}}));
 return sent[0].dirty;
}
(async()=>{
 assert.equal(leave(),false);assert.equal(host(),false);
 for(const phase of ['timer','flight','failed']){
   el.value='new '+phase;
   ctx.state.draft={id:'a',text:el.value,dirty:true};
   ctx.state.saveTimer=phase==='timer'?1:null;
   ctx.state.saving=phase==='flight'?Promise.resolve():null;
   ctx.state.offline=phase==='failed';
   assert.equal(leave(),true,phase);
   assert.equal(host(),true,phase);
   await ctx.selectNight('b');
   assert.equal(ctx.state.selectedTarget,'a');
   await ctx.selectVolume('v2');
   assert.equal(ctx.state.activeVolumeId,undefined);
   ctx.toggleShelf();
   await new Promise(r=>setImmediate(r));
   assert.equal(ctx.state.viewMode,'night');
 }
 // A visible change without an input event is also unconfirmed text.
 ctx.state.draft={id:'a',text:'old',dirty:false};el.value='changed';
 assert.equal(leave(),true);assert.equal(host(),true);
 success=true;
 await ctx.selectNight('a');
 assert.equal(leave(),false);assert.equal(host(),false);
 ctx.state.draft.dirty=false;ctx.state.saving=null;ctx.state.saveTimer=null;
 const before=loaded;
 await ctx.selectNight('b');
 assert.equal(ctx.state.selectedTarget,'b');
 assert.equal(loaded,before+1);
})().catch(e=>{console.error(e);process.exit(1);});
"""


def test_unconfirmed_text_blocks_leaving_navigation_and_marks_host_dirty():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    r = subprocess.run([node, "-e", SCRIPT, str(ROOT / "prod/dry_sys/static/app.js")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
