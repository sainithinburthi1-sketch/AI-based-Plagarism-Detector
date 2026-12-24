const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { execFileSync } = require("node:child_process");
const { JSDOM } = require("jsdom");

const source = readFileSync("static/js/main.js", "utf8");
const html = execFileSync("python", ["-c", `
import tempfile
from app import create_app
with tempfile.TemporaryDirectory() as directory:
    app = create_app({"TESTING": True, "DATABASE_URL":f"sqlite:///{directory}/ui.db","SECRET_KEY":"test","SESSION_COOKIE_SECURE":False})
    client=app.test_client()
    client.get("/register")
    with client.session_transaction() as s: token=s["csrf"]
    client.post("/register",data={"username":"tester","password":"test-password-123","csrf_token":token})
    print(client.get("/").get_data(as_text=True))
`], {encoding:"utf8", env:{...process.env, SEMANTIC_ENABLED:"0"}});

test("dashboard controls, scan request, no-source warning, safe rendering and history", async () => {
  const dom = new JSDOM(html, {url:"http://localhost:5000", runScripts:"outside-only", pretendToBeVisual:true});
  const {window} = dom, $=id=>window.document.getElementById(id);
  const calls=[], alerts=[];
  window.alert=msg=>alerts.push(msg);
  window.confirm=()=>true;
  const csrf=window.document.querySelector('meta[name="csrf-token"]').content;
  const result={
    scan_id:"safe-id", filename:"<img src=x onerror=alert(1)>", timestamp:"2026-12-24T00:00:00+00:00",
    processing_time_sec:1,word_count:4,overall_score:null,exact_match_percent:null,paraphrased_percent:null,unique_percent:null,
    exact_count:0,paraphrase_count:0,unique_count:0,engine:"none",analysis_status:"insufficient_sources",reference_sentences:0,references_truncated:false,
    thresholds:{near_copy:88,paraphrase:68},web_coverage:{status:"unavailable",pages:0,snippets:0},
    disclaimer:"Similarity is not proof of originality.",sentence_results:[{status:"unassessed",text:"<script>fake()</script>",match_kind:"unassessed",similarity:null}],
    sources_summary:[]
  };
  window.fetch=async (path,options)=>{
    calls.push([path,options]);
    let payload=path==="/api/history"?[result]:path==="/api/repository"?{files:[],stats:{total_files:0,total_sentences:0,total_size_mb:0}}:result;
    return {ok:true,status:200,json:async()=>payload};
  };
  const ready=new Promise(resolve=>window.document.addEventListener("DOMContentLoaded",resolve,{once:true}));
  window.eval(source);
  await ready;
  assert.equal($("chk-web").checked,false);
  $("btn-load-sample").click();
  assert.ok($("text-input").value.length>100);
  $("range-exact").value="80"; $("range-exact").dispatchEvent(new window.Event("input"));
  assert.equal($("range-paraphrase").max,"79");
  await $("btn-run-check").onclick();
  assert.equal(calls[0][0],"/api/check");
  assert.equal(calls[0][1].headers["X-CSRF-Token"],csrf);
  assert.equal(calls[0][1].body.get("check_web"),"false");
  assert.match($("analysis-notice").textContent,/No usable reference sources/);
  assert.equal($("res-score-overall").textContent,"—");
  assert.equal($("res-doc-filename").querySelector("img"),null);
  assert.equal($("sentence-highlight-box").querySelector("script"),null);
  window.document.querySelector('[data-tab="history"]').click();
  await new Promise(resolve=>setTimeout(resolve,10));
  assert.ok($("history-table-body").textContent.includes("safe-id"));
  const view=[...$("history-table-body").querySelectorAll("button")].find(el=>el.textContent==="View");
  await view.onclick();
  assert.equal(calls.at(-1)[0],"/api/scans/safe-id");
  assert.equal(alerts.length,0);
  window.close();
});
