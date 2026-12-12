"""Real page routing/filtering with a synthetic canvas event bridge."""
import importlib.util
from contextlib import closing
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from memory_training.knowledge_store import KnowledgeStore
from memory_training.knowledge_graph import KnowledgeGraph
from early_winter.workbench.knowledge_projects import KnowledgeProjects
from early_winter.workbench.knowledge_hierarchy import publish_hierarchy

HAS_UI = all(importlib.util.find_spec(name) is not None for name in ("streamlit", "plotly", "dotenv"))
if HAS_UI:
    from streamlit.testing.v1 import AppTest
    import streamlit as st


@unittest.skipUnless(HAS_UI, "Optional workbench dependencies are not installed")
class ConstellationUITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="star-ui-", dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.store = KnowledgeStore(self.directory / "knowledge.db")
        self.a = self.store.import_source("a.txt", b"Alpha unique momentum", "來源甲")
        self.b = self.store.import_source("b.txt", b"Beta conditions only", "來源乙")
        self.c = self.store.import_source("c.txt", b"Gamma isolated knowledge", "來源丙")
        self.left, self.right, self.isolated = [self.store.source_detail(s["id"])["memories"][0] for s in (self.a, self.b, self.c)]
        self.graph = KnowledgeGraph(self.store)
        self.graph.add_relation(self.left["id"], self.right["id"], "qualifies", "合成條件與依據")
        self.start_patch(patch.dict(os.environ, {
            "EARLY_WINTER_KNOWLEDGE_DB": str(self.store.path),
            "EARLY_WINTER_WORKBENCH_DB": str(self.directory / "workbench.db"),
            "LLM_PROVIDER": "deepseek", "OPENAI_API_KEY": "", "DEEPSEEK_API_KEY": "", "XAI_API_KEY": "",
            "ANTHROPIC_API_KEY": "", "GEMINI_API_KEY": "", "OPENROUTER_API_KEY": "", "OPENAI_BASE_URL": "",
        }))
        self.start_patch(patch("dotenv.load_dotenv", return_value=False))
        self.chat = self.start_patch(patch("early_winter.workbench.chat.complete_chat", side_effect=AssertionError("No model requests")))
        self.learn = self.start_patch(patch("early_winter.workbench.knowledge_learning.request_json", side_effect=AssertionError("No model requests")))
        self.canvas = self.start_patch(patch("early_winter.workbench.constellation_ui.render_constellation", return_value=SimpleNamespace(selected_id=None)))
        st.cache_data.clear()
        st.cache_resource.clear()
        self.addCleanup(st.cache_data.clear)
        self.addCleanup(st.cache_resource.clear)

    def start_patch(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def app(self):
        app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30)
        app.session_state["workspace"] = "識海星圖"
        app.run()
        self.clean(app)
        return app

    def clean(self, app):
        self.assertFalse(app.exception, [row.message for row in app.exception])
        self.assertFalse(app.error, [row.value for row in app.error])
        self.chat.assert_not_called()
        self.learn.assert_not_called()

    def payload(self):
        return self.canvas.call_args.args[0]

    def configure_hierarchy(self, *, cross_project_shared=False):
        """Publish real ready memories, not a mocked hierarchy projection."""
        def derive(text, parent):
            return self.store.add_derived_memory(text, parent_memory_ids=[parent], kind='summary')['id']
        self.method_a = derive('研究方法甲：先查實物約束', self.left['id'])
        self.method_shared = derive('研究方法丙：核對口徑', self.left['id'])
        self.method_b = derive('研究方法乙：檢查反證', self.right['id'])
        self.case_shared = derive('共用案例：同一材料可問兩種問題', self.left['id'])
        self.case_a = derive('UniqueCaseA：先查電力合約再看股價', self.left['id'])
        self.case_b = derive('UniqueCaseB：出現反例就重估', self.right['id'])
        roles = [(self.left['id'], 'evidence'), (self.right['id'], 'evidence'),
                 (self.isolated['id'], 'evidence'), (self.method_a, 'method'),
                 (self.method_shared, 'method'), (self.method_b, 'method'),
                 (self.case_shared, 'case'), (self.case_a, 'case'), (self.case_b, 'case')]
        for ident, _ in roles:
            ticket = self.store.begin_memory_learning(ident)
            self.store.complete_memory_learning(ticket, dict(summary='合成已讀理解', conditions='口徑一致',
                limitations='測試資料不代表實際成效', research_use='用於方法追溯', source_quote=ticket['text']))
        links = [(self.method_a, self.case_shared), (self.method_a, self.case_a),
                 (self.method_shared, self.case_shared), (self.method_b, self.case_b)]
        if cross_project_shared:
            links.append((self.method_b, self.case_shared))
        with closing(self.store._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            publish_hierarchy(db,
                [dict(note_id=ident, role=role, key=f'ui-{ident}', position=i)
                 for i, (ident, role) in enumerate(roles)],
                [dict(method_id=method, case_id=case, reason='合成案例歸屬，並非支持關係', position=i)
                 for i, (method, case) in enumerate(links)])
        manager = KnowledgeProjects(self.store)
        manager.save_project('分析師', [self.a['id'], self.c['id']])
        manager.save_project('蠟燭圖', [self.b['id']])
        self.graph.add_relation(self.method_a, self.method_b, 'qualifies', '真實保存的跨專案條件關係')
        return {self.method_a, self.method_shared, self.method_b}

    def test_sidebar_route_is_available_without_credentials_or_model_calls(self):
        app = self.app()
        self.assertIn("識海星圖", app.segmented_control(key="ew_leaf").options)
        self.assertEqual(len(self.payload()["nodes"]), 3)
        self.assertEqual(len(self.payload()["edges"]), 1)
        app.run()
        self.clean(app)

    def test_source_search_and_isolated_filters_change_the_real_projection(self):
        app = self.app()
        app.text_input(key="ew_star_query").set_value("Alpha").run()
        self.clean(app)
        self.assertEqual({n["id"] for n in self.payload()["nodes"]}, {self.left["id"], self.right["id"]})
        app.text_input(key="ew_star_query").set_value("").run()
        app.multiselect(key="ew_star_sources").set_value([self.a["id"]]).run()
        self.clean(app)
        self.assertEqual([n["id"] for n in self.payload()["nodes"]], [self.left["id"]])
        self.assertEqual(self.payload()["edges"], [])
        app.toggle(key="ew_star_isolated").set_value(False).run()
        self.clean(app)
        self.assertTrue(any("沒有可顯示" in item.value for item in app.info))

    def test_canvas_selection_opens_details_and_navigates_to_original_memory(self):
        self.canvas.return_value = SimpleNamespace(selected_id=self.left["id"])
        app = self.app()
        self.assertEqual(app.selectbox(key="ew_star_selected").value, self.left["id"])
        self.assertTrue(any(self.left["text"] in row.value for row in app.text))
        app.button(key="ew_star_open_memory").click().run()
        self.clean(app)
        self.assertEqual(app.session_state["workspace"], "記憶追溯")
        self.assertEqual(app.session_state["ew_memory_id"], self.left["id"])
        app.button(key="ew_open_constellation").click().run()
        self.clean(app)
        self.assertEqual(app.session_state["workspace"], "識海星圖")

    def test_invalid_canvas_ids_do_not_open_unscoped_or_missing_memories(self):
        app = self.app()
        for invalid in (999999, True, -1, "1"):
            self.canvas.return_value = SimpleNamespace(selected_id=invalid)
            app.run()
            self.clean(app)
            self.assertIsNone(app.selectbox(key="ew_star_selected").value)

    def test_clear_event_and_deleted_focus_remove_details_and_old_content(self):
        app = self.app()
        app.selectbox(key="ew_star_selected").select(self.left["id"]).run()
        self.canvas.return_value = SimpleNamespace(selected_id=0)
        app.run()
        self.clean(app)
        self.assertIsNone(app.selectbox(key="ew_star_selected").value)
        self.canvas.return_value = SimpleNamespace(selected_id=None)
        app.selectbox(key="ew_star_selected").select(self.left["id"]).run()
        app.toggle(key="ew_star_local").set_value(True).run()
        self.store.delete_source(self.a["id"])
        app.run()
        self.clean(app)
        self.assertNotIn(self.left["id"], [node["id"] for node in self.payload()["nodes"]])
        self.assertFalse(any(self.left["text"] in row.value for row in app.text))

    def test_candidates_are_optional_and_empty_scope_stays_empty(self):
        self.graph.add_relation(self.right["id"], self.isolated["id"], "related", "待確認合成候選", status="candidate")
        app = self.app()
        self.assertEqual(len(self.payload()["edges"]), 1)
        app.toggle(key="ew_star_candidates").set_value(True).run()
        self.clean(app)
        self.assertEqual(len(self.payload()["edges"]), 2)
        app.multiselect(key="ew_star_sources").set_value([]).run()
        self.clean(app)
        self.assertTrue(any("沒有可顯示" in row.value for row in app.info))

    def test_empty_library_has_clear_import_action(self):
        for source in (self.a, self.b, self.c):
            self.store.delete_source(source["id"])
        app = self.app()
        self.canvas.assert_not_called()
        app.button(key="ew_star_import").click().run()
        self.clean(app)
        self.assertEqual(app.session_state["workspace"], "知識庫")

    def test_project_settings_persist_multi_source_grouping_without_model_requests(self):
        app = self.app()
        app.text_input(key='ew_star_project_name_new').set_value('統一研究')
        app.multiselect(key='ew_star_project_sources_new').set_value([self.b['id'], self.c['id']])
        next(button for button in app.button if button.label == '儲存恆星設定').click().run()
        self.clean(app)
        saved = [p for p in KnowledgeProjects(self.store).list_projects() if p['configured']]
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]['name'], '統一研究')
        self.assertEqual(set(saved[0]['source_ids']), {self.b['id'], self.c['id']})
        self.assertEqual(len(self.payload()['projects']), 2)
        self.assertTrue(self.payload()['edges'][0]['cross_system'])
        restarted = self.app()
        self.clean(restarted)
        self.assertEqual(len(self.payload()['projects']), 2)

    def test_project_click_focus_preserves_other_system_relationship_endpoints(self):
        manager = KnowledgeProjects(self.store)
        project = manager.save_project('甲專案', [self.a['id']])
        manager.save_project('乙專案', [self.b['id'], self.c['id']])
        self.canvas.return_value = SimpleNamespace(selected_id=None, project_id=project)
        app = self.app()
        self.clean(app)
        self.assertEqual(app.selectbox(key='ew_star_project').value, project)
        self.assertEqual(self.canvas.call_args.kwargs['project_id'], project)
        self.assertEqual({node['id'] for node in self.payload()['nodes']},
                         {self.left['id'], self.right['id'], self.isolated['id']})
        self.assertEqual(self.payload()['cross_system_edges'], 1)
        self.canvas.return_value = SimpleNamespace(selected_id=None, project_id='invalid')
        app.run()
        self.clean(app)
        self.assertEqual(app.selectbox(key='ew_star_project').value, project)

    def test_project_dropdown_replaces_previous_planet_focus(self):
        manager = KnowledgeProjects(self.store)
        manager.save_project('甲專案', [self.a['id']])
        other = manager.save_project('乙專案', [self.b['id'], self.c['id']])
        app = self.app()
        app.selectbox(key='ew_star_selected').select(self.left['id']).run()
        app.toggle(key='ew_star_local').set_value(True).run()
        app.selectbox(key='ew_star_project').select(other).run()
        self.clean(app)
        self.assertIsNone(app.selectbox(key='ew_star_selected').value)
        self.assertEqual(self.canvas.call_args.kwargs['project_id'], other)
        self.assertIsNone(self.canvas.call_args.kwargs['selected_id'])
        self.assertEqual(len(self.payload()['nodes']), 3)
        self.assertEqual(self.payload()['cross_system_edges'], 1)

    def test_method_view_starts_collapsed_and_all_view_keeps_original_pages_available(self):
        methods = self.configure_hierarchy()
        app = self.app()
        self.assertEqual(app.segmented_control(key='ew_star_view').value, 'methods')
        self.assertEqual({n['id'] for n in self.payload()['nodes']}, methods)
        self.assertEqual(self.payload()['hierarchy']['visible_cases'], 0)
        self.assertEqual(self.payload()['cross_system_edges'], 1)
        self.assertTrue(any(metric.label == '核心方法' and metric.value == '3' for metric in app.metric))
        app.segmented_control(key='ew_star_view').set_value('all').run()
        self.clean(app)
        self.assertEqual(len(self.payload()['nodes']), 9)
        self.assertIn(self.left['id'], {n['id'] for n in self.payload()['nodes']})
        self.assertFalse(any(n.get('parent_method_id') for n in self.payload()['nodes']))

    def test_click_method_expands_only_its_cases_and_switch_replaces_satellites(self):
        methods = self.configure_hierarchy()
        self.canvas.return_value = SimpleNamespace(selected_id=self.method_a)
        app = self.app()
        self.assertEqual({n['id'] for n in self.payload()['nodes']}, methods | {self.case_a, self.case_shared})
        self.assertEqual(self.payload()['hierarchy']['expanded_method_id'], self.method_a)
        self.assertEqual(self.payload()['cross_system_edges'], 1)
        self.assertEqual(len(self.payload()['edges']), 1)  # Membership did not invent supports/related edges.
        self.canvas.return_value = SimpleNamespace(selected_id=self.method_b)
        app.run()
        self.clean(app)
        self.assertEqual({n['id'] for n in self.payload()['nodes']}, methods | {self.case_b})
        self.assertEqual(self.payload()['hierarchy']['expanded_method_id'], self.method_b)
        self.assertEqual(self.payload()['cross_system_edges'], 1)
        self.canvas.return_value = SimpleNamespace(selected_id=None)
        app.button(key='ew_star_collapse_cases').click().run()
        self.clean(app)
        self.assertEqual({n['id'] for n in self.payload()['nodes']}, methods)
        self.assertIsNone(self.payload()['hierarchy']['expanded_method_id'])

    def test_dropdown_expands_shared_case_once_and_case_click_keeps_other_methods(self):
        methods = self.configure_hierarchy()
        app = self.app()
        app.selectbox(key='ew_star_selected').select(self.method_shared).run()
        self.clean(app)
        self.assertEqual({n['id'] for n in self.payload()['nodes']}, methods | {self.case_shared})
        shared = next(n for n in self.payload()['nodes'] if n['id'] == self.case_shared)
        self.assertEqual(shared['parent_method_id'], self.method_shared)
        self.assertEqual(set(shared['method_ids']), {self.method_a, self.method_shared})
        self.canvas.return_value = SimpleNamespace(selected_id=self.case_shared)
        app.run()
        self.clean(app)
        self.assertEqual(self.payload()['hierarchy']['expanded_method_id'], self.method_shared)
        self.assertEqual({n['id'] for n in self.payload()['nodes']}, methods | {self.case_shared})
        self.assertTrue(any('多個方法共用' in row.value for row in app.caption))
        self.assertFalse(self.payload()['focus_id'])

    def test_case_search_and_evidence_navigation_do_not_draw_raw_pages(self):
        self.configure_hierarchy()
        app = self.app()
        app.text_input(key='ew_star_query').set_value('UniqueCaseA').run()
        self.clean(app)
        ids = {n['id'] for n in self.payload()['nodes']}
        self.assertIn(self.case_a, ids)
        self.assertIn(self.method_a, ids)
        self.assertNotIn(self.left['id'], ids)
        app.selectbox(key='ew_star_selected').select(self.case_a).run()
        self.clean(app)
        self.assertEqual(app.selectbox(key=f'ew_star_evidence_{self.case_a}').value, self.left['id'])
        app.button(key=f'ew_star_open_evidence_{self.case_a}').click().run()
        self.clean(app)
        self.assertEqual(app.session_state['workspace'], '記憶追溯')
        self.assertEqual(app.session_state['ew_memory_id'], self.left['id'])

    def test_method_scope_change_clears_stale_expansion_and_preserves_source_boundary(self):
        self.configure_hierarchy()
        app = self.app()
        app.selectbox(key='ew_star_selected').select(self.method_a).run()
        app.multiselect(key='ew_star_sources').set_value([self.b['id']]).run()
        self.clean(app)
        self.assertEqual([n['id'] for n in self.payload()['nodes']], [self.method_b])
        self.assertIsNone(self.payload()['hierarchy']['expanded_method_id'])
        self.assertIsNone(app.selectbox(key='ew_star_selected').value)
        self.assertEqual(self.payload()['cross_system_edges'], 0)

    def test_searching_method_then_selecting_it_still_expands_its_cases(self):
        self.configure_hierarchy()
        app = self.app()
        app.text_input(key='ew_star_query').set_value('研究方法丙').run()
        app.selectbox(key='ew_star_selected').select(self.method_shared).run()
        self.clean(app)
        self.assertIn(self.case_shared, {n['id'] for n in self.payload()['nodes']})
        self.assertEqual(self.payload()['hierarchy']['expanded_method_id'], self.method_shared)

    def test_cross_project_shared_case_labels_display_system_and_preserves_source(self):
        self.configure_hierarchy(cross_project_shared=True)
        self.graph.add_relation(self.method_a, self.case_shared, 'related', '同一案例對原方法的語義關聯')
        app = self.app()
        app.selectbox(key='ew_star_selected').select(self.method_b).run()
        app.selectbox(key='ew_star_selected').select(self.case_shared).run()
        self.clean(app)
        node = next(n for n in self.payload()['nodes'] if n['id'] == self.case_shared)
        self.assertEqual(node['display_project_name'], '蠟燭圖')
        self.assertEqual(node['project_names'], ['分析師'])
        self.assertEqual(node['source_ids'], [self.a['id']])
        self.assertTrue(any('目前顯示於：蠟燭圖' in row.value for row in app.caption))
        self.assertTrue(any('跨星系連線：分析師 → 蠟燭圖' in row.value for row in app.caption))


@unittest.skipUnless(HAS_UI and shutil.which('node'), 'Canvas geometry requires Node and optional UI dependencies')
class ConstellationCanvasGeometryTests(unittest.TestCase):
    def run_canvas(self, checks):
        from early_winter.workbench.constellation_canvas import JS
        result = subprocess.run(['node', '--input-type=module', '-'], input=JS + '\n' + checks,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_satellites_are_relative_unique_and_do_not_move_method_orbits(self):
        self.run_canvas(r"""
const check=(ok,message)=>{if(!ok)throw new Error(message)};
const planets=[1,2,3,4,5,6].map((id,i)=>({id,project_id:'a',hierarchy_role:'method',
 orbit_ring:0,orbit_radius:170,orbit_angle:i*Math.PI/3,case_count:21}));
const cases=planets.flatMap(p=>Array.from({length:21},(_,i)=>({id:100+p.id*30+i,project_id:'a',
 hierarchy_role:'case',parent_method_id:p.id,method_ids:[p.id],
 satellite_radius:46+Math.floor(i/10)*24,satellite_angle:2*Math.PI*(i%10)/10})));
const base={view:'methods',hierarchy:{configured:true},projects:[{id:'a',orbit_radius:170}],nodes:planets,edges:[]};
const closed={elapsed:0},opened={elapsed:0};layout(closed,base);place(closed);
layout(opened,{...base,nodes:[...planets,...cases]});place(opened);
for(const p of planets){const a=closed.byId.get(p.id),b=opened.byId.get(p.id);
 check(a.x===b.x&&a.y===b.y,'Expanding cases moved a core method');
 check(radius(b)>radius(opened.byId.get(100+p.id*30))*2,'Satellite is not visibly smaller');}
check(opened.edges.length===0,'Orbit membership invented semantic edges');
check(opened.nodes.length===new Set(opened.nodes.map(n=>n.id)).size,'Duplicated case IDs');
for(const elapsed of [0,30,120,600]){opened.elapsed=elapsed;place(opened);
 for(const n of opened.nodes){check(Number.isFinite(n.x)&&Number.isFinite(n.y),'Invalid position');
  if(satellite(opened,n)){const p=opened.byId.get(n.parent_method_id),dx=n.x-p.x,dy=(n.y-p.y)/.86;
   check(Math.abs(Math.hypot(dx,dy)-n.satellite_radius)<1e-8,'Case does not orbit its method');}}
 for(let i=0;i<opened.nodes.length;i++)for(let j=0;j<i;j++){
  const a=opened.nodes[i],b=opened.nodes[j];check(Math.hypot(a.x-b.x,a.y-b.y)>radius(a)+radius(b)+2,'Visible bodies overlap');}}
""")

    def test_all_view_case_without_parent_uses_regular_orbit_and_keeps_cross_edges(self):
        self.run_canvas(r"""
const s={elapsed:0},payload={view:'all',hierarchy:{configured:true},
 projects:[{id:'a',orbit_radius:68},{id:'b',orbit_radius:68}],
 nodes:[{id:1,project_id:'a',hierarchy_role:'case',orbit_radius:68,orbit_angle:0},
        {id:2,project_id:'b',hierarchy_role:'method',orbit_radius:68,orbit_angle:0}],
 edges:[{from_id:1,to_id:2,kind:'qualifies',cross_system:true}]};
layout(s,payload);place(s);
if(satellite(s,s.byId.get(1)))throw new Error('All-view case became an orphan satellite');
if(Math.abs(s.byId.get(1).x-s.projectMap.get('a').x-68)>1e-8)throw new Error('Regular orbit missing');
if(s.edges.length!==1||!s.byId.has(s.edges[0].from_id)||!s.byId.has(s.edges[0].to_id))throw new Error('Cross-system edge endpoint lost');
""")

    def test_focus_camera_follows_expansion_and_respects_user_view_changes(self):
        self.run_canvas(r"""
const check=(ok,message)=>{if(!ok)throw new Error(message)};
const s={elapsed:0,w:852,h:690,zoom:.29,tx:0,ty:0,disposed:true,cameraTarget:null,expandedMethod:null};
const payload={view:'methods',hierarchy:{configured:true,expanded_method_id:1},
 projects:[{id:'a',name:'分析師',orbit_radius:170}],
 nodes:[{id:1,project_id:'a',hierarchy_role:'method',orbit_radius:170,orbit_angle:0,case_count:8},
        {id:2,project_id:'a',hierarchy_role:'method',orbit_radius:170,orbit_angle:Math.PI,case_count:1},
        ...Array.from({length:8},(_,i)=>({id:10+i,project_id:'a',hierarchy_role:'case',parent_method_id:1,
          satellite_radius:46,satellite_angle:i*Math.PI/4}))],edges:[{from_id:1,to_id:2,kind:'related'}]};
layout(s,payload);place(s);syncCamera(s,payload);
check(s.zoom>=1.5&&s.cameraTarget===1,'New method did not receive a readable camera frame');
let p=screen(s,s.byId.get(1));check(Math.abs(p.x-s.w/2)<1e-8&&Math.abs(p.y-s.h/2-24)<1e-8,'Method is not centered');
for(const n of s.nodes.filter(n=>n.parent_method_id===1)){const q=screen(s,n);check(q.x>40&&q.x<s.w-40&&q.y>120&&q.y<s.h-70,'Focused case clipped by toolbar or canvas')}
const focusedZoom=s.zoom;s.elapsed=300;place(s);followCamera(s);p=screen(s,s.byId.get(1));
check(Math.abs(p.x-s.w/2)<1e-8,'Moving method escaped its camera');
s.selected=10;syncCamera(s,payload);check(s.zoom===focusedZoom&&s.cameraTarget===1,'Case selection reframed the camera');
zoom(s,.8);const manual=[s.zoom,s.tx,s.ty];syncCamera(s,payload);s.elapsed=600;place(s);followCamera(s);
check(s.cameraTarget===null&&manual.every((v,i)=>v===[s.zoom,s.tx,s.ty][i]),'Manual zoom did not release following');
detachCamera(s);s.tx=123;s.ty=99;syncCamera(s,payload);check(s.tx===123&&s.ty===99,'Ordinary rerun overwrote a pan');
reset(s);const overview=[s.zoom,s.tx,s.ty];syncCamera(s,payload);check(overview.every((v,i)=>v===[s.zoom,s.tx,s.ty][i]),'User reset reactivated auto-focus');
const next={...payload,hierarchy:{configured:true,expanded_method_id:2}};syncCamera(s,next);check(s.cameraTarget===2,'Switching methods did not focus the new method');
syncCamera(s,{...payload,hierarchy:{configured:true,expanded_method_id:null}});check(s.cameraTarget===null&&s.expandedMethod===null,'Collapse did not release focus');
check(s.nodes.length===10&&s.edges.length===1,'Camera changed graph membership or real edges');
""")

    def test_star_label_reservations_cover_both_label_lines(self):
        self.run_canvas(r"""
const s={w:852,h:690,tx:0,ty:0,zoom:.29,ctx:{measureText:text=>({width:text.length*13})},
 projects:[{id:'a',name:'致富金融分析師',x:0,y:0}]};
const box=starLabelBoxes(s)[0],q=screen(s,s.projects[0]),r=Math.max(12,24*Math.sqrt(s.zoom));
for(const y of [q.y+r+22,q.y+r+37])if(!(y>=box.y&&y<=box.y+box.h))throw new Error('Project label is outside reserved space');
if(!(box.x<q.x&&box.x+box.w>q.x&&box.w>=100))throw new Error('Invalid project-label reservation');
""")

    def test_component_updates_and_dom_remount_preserve_pause_and_manual_camera(self):
        self.run_canvas(r"""
const check=(ok,message)=>{if(!ok)throw new Error(message)};
globalThis.requestAnimationFrame=()=>1;globalThis.cancelAnimationFrame=()=>{};globalThis.devicePixelRatio=1;
globalThis.ResizeObserver=class{observe(){}disconnect(){}};
globalThis.matchMedia=()=>({matches:false,addEventListener(){},removeEventListener(){}});
function surface(){const ctx={setTransform(){}},canvas={getContext:()=>ctx,getBoundingClientRect:()=>({width:852,height:690,left:0,top:0}),
 addEventListener(){},removeEventListener(){},style:{}},children=new Map(['strong','span','small'].map(x=>[x,{}])),tip={style:{},querySelector:k=>children.get(k)};
 const element=()=>({setAttribute(name,value){this[name]=value}});
 Object.assign(canvas,element());
 const buttons=['zoom-out','zoom-in','reset','motion'].map(action=>({...element(),dataset:{action}}));
 const legend=Array.from({length:6},()=>({lastChild:{}}));
 const parts=new Map([['.sky',canvas],['.starview',element()],['.sky-tooltip',tip],['.sky-live',{}],['.zoom-level',element()],['.sky-counts',{}],['.sky-hint',{}],['[data-action="motion"]',buttons[3]],
 ['.sky-tools',element()],['.sky-brand strong',element()],['.sky-legend',element()]]);
 for(const b of buttons)parts.set('[data-action='+b.dataset.action+']',b);
 return{querySelector:k=>parts.get(k),querySelectorAll:k=>k==='.sky-legend span'?legend:buttons,buttons}}
const base={view:'methods',hierarchy:{configured:true,expanded_method_id:null},projects:[{id:'p',name:'研究',orbit_radius:170}],
 nodes:[{id:1,project_id:'p',hierarchy_role:'method',orbit_radius:170,orbit_angle:0,case_count:1}],edges:[]};
const opened={...base,hierarchy:{configured:true,expanded_method_id:1},nodes:[...base.nodes,
 {id:2,project_id:'p',hierarchy_role:'case',parent_method_id:1,satellite_radius:46,satellite_angle:0}]};
const first=surface(),bridge=(parent,payload,key='lifecycle-test')=>({parentElement:parent,name:'stars',data:{payload,animate:true,view_key:key},setTriggerValue(){}});
let cleanup=renderComponent(bridge(first,base)),s=instances.get(first);first.buttons[3].onclick();
check(first.querySelector('.starview')['aria-label'].includes('核心方法'),'Missing translated map label');
check(s.userPaused&&!s.motion,'Pause button did not stop motion');
renderComponent(bridge(first,opened));check(s.userPaused&&!s.motion&&s.zoom>=1.5,'Ordinary component update reset pause or focus');
zoom(s,.7);s.tx+=32;s.ty-=19;remember(s);const manual=[s.zoom,s.tx,s.ty,s.elapsed];cleanup();
const second=surface();let cleanup2=renderComponent(bridge(second,opened)),t=instances.get(second);
check(t.userPaused&&!t.motion,'CCv2 DOM remount lost paused preference');
check(manual.every((v,i)=>v===[t.zoom,t.tx,t.ty,t.elapsed][i]),'DOM remount lost manual camera');
check(t.cameraTarget===null&&t.expandedMethod===1,'Remount incorrectly followed an already expanded method');
const third=surface();renderComponent(bridge(third,opened));const u=instances.get(third);zoom(u,.8);const newest=u.zoom;cleanup2();
check(viewStates.get('lifecycle-test').zoom===newest,'Late old cleanup overwrote the new instance');
const other=surface();renderComponent(bridge(other,base,'independent-test'));check(instances.get(other).motion,'Pause leaked to another widget key');
check(!('nodes' in viewStates.get('lifecycle-test')),'View persistence retained knowledge content');
""")


if __name__ == "__main__":
    unittest.main()
