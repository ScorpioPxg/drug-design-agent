/** Knowledge Graph Explorer */
(function() {
'use strict';

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

let _cy = null;
let _graphData = null;

// ===================== Init =====================
async function init() {
  bindEvents();
  await loadStats();
  await loadTargets();
  // 自动加载图谱（如果有数据）
  await loadGraph();
}

function bindEvents() {
  $('#search-input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') doSearch();
  });
  $('#btn-apply-filter').addEventListener('click', () => loadGraph());
  // 下拉框变化时自动加载
  $('#filter-target').addEventListener('change', () => loadGraph());
  $('#btn-fit').addEventListener('click', () => _cy && _cy.fit(undefined, 30));
  $('#btn-zoom-in').addEventListener('click', () => _cy && _cy.zoom({ level: _cy.zoom() * 1.3, renderedPosition: { x: _cy.width() / 2, y: _cy.height() / 2 } }));
  $('#btn-zoom-out').addEventListener('click', () => _cy && _cy.zoom({ level: _cy.zoom() / 1.3, renderedPosition: { x: _cy.width() / 2, y: _cy.height() / 2 } }));
  $('#btn-layout').addEventListener('click', () => runLayout());
  $('#btn-export').addEventListener('click', exportImage);

  // Node click → detail panel
  $('#cy').addEventListener('click', (e) => {
    // handled by cy.on below
  });
}

// ===================== Stats =====================
async function loadStats() {
  try {
    const resp = await fetch('/api/graph/summary');
    const data = await resp.json();
    const o = data.overall || {};
    $('#stat-pills').innerHTML = `
      <span class="stat-pill">论文 ${o.papers || 0}</span>
      <span class="stat-pill">化合物 ${o.compounds || 0}</span>
      <span class="stat-pill">靶点 ${o.targets || 0}</span>
      <span class="stat-pill">骨架 ${o.scaffolds || 0}</span>
    `;
  } catch(e) { console.error(e); }
}

// ===================== Targets =====================
async function loadTargets() {
  try {
    const resp = await fetch('/api/graph/targets');
    const targets = await resp.json();
    const sel = $('#filter-target');
    sel.innerHTML = '<option value="">全部靶点</option>';
    targets.forEach(t => {
      sel.innerHTML += `<option value="${esc(t.name)}">${esc(t.name)} (${t.compound_count || 0})</option>`;
    });
  } catch(e) { console.error(e); }
}

// ===================== Search =====================
async function doSearch() {
  const query = $('#search-input').value.trim();
  if (!query) return;

  // Search papers via FTS5
  try {
    const resp = await fetch(`/api/graph/search?q=${encodeURIComponent(query)}`);
    const results = await resp.json();

    if (results.papers && results.papers.length) {
      // Load graph filtered by the first matching target or query
      await loadGraph(query);
    } else {
      // Try loading graph by target name
      await loadGraph(query);
    }
  } catch(e) { console.error(e); }
}

// ===================== Load Graph =====================
async function loadGraph(targetName) {
  const target = targetName || $('#filter-target').value || '';
  const types = [];
  $$('#filter-types input:checked').forEach(cb => types.push(cb.value));

  try {
    const url = `/api/graph/export?target=${encodeURIComponent(target)}`;
    const resp = await fetch(url);
    const data = await resp.json();

    if (!data.nodes || !data.nodes.length) {
      $('#graph-empty').classList.remove('hidden');
      $('#cy').style.display = 'none';
      $('#graph-legend').style.display = 'none';
      return;
    }

    // Filter by selected types
    if (types.length > 0) {
      data.nodes = data.nodes.filter(n => types.includes(n.data.type));
      const nodeIds = new Set(data.nodes.map(n => n.data.id));
      data.edges = data.edges.filter(e => nodeIds.has(e.data.source) && nodeIds.has(e.data.target));
    }

    _graphData = data;
    renderGraph(data);
    renderTimeline(target);
    $('#graph-empty').classList.add('hidden');
    $('#cy').style.display = 'block';
    $('#graph-legend').style.display = 'block';
  } catch(e) {
    console.error(e);
  }
}

// ===================== Render Graph =====================
function renderGraph(data) {
  if (_cy) { _cy.destroy(); _cy = null; }

  _cy = cytoscape({
    container: $('#cy'),
    elements: {
      nodes: data.nodes.map(n => ({
        data: { ...n.data, label: n.data.label || n.data.id },
        classes: n.data.type,
      })),
      edges: data.edges.map(e => ({
        data: {
          ...e.data,
          lineColor: _edgeColor(e.data.type),
          lineWidth: e.data.weight || _edgeWidth(e.data.type),
        },
        classes: e.data.type,
      })),
    },
    style: [
      {
        selector: 'node',
        style: {
          'label': 'data(label)',
          'font-size': 9,
          'text-valign': 'bottom',
          'text-halign': 'center',
          'color': '#1a1c1e',
          'text-margin-y': 4,
          'width': 30, 'height': 30,
          'border-width': 1.5,
          'border-color': '#e4e1dc',
          'text-max-width': '80px',
          'text-wrap': 'ellipsis',
        }
      },
      { selector: 'node.paper',     style: { 'shape': 'rectangle',       'background-color': '#3498DB', 'width': 28, 'height': 28 } },
      { selector: 'node.compound',  style: { 'shape': 'ellipse',         'background-color': '#2ECC71', 'width': 34, 'height': 34 } },
      { selector: 'node.target',    style: { 'shape': 'diamond',         'background-color': '#E74C3C', 'width': 42, 'height': 42, 'font-size': 10, 'font-weight': 'bold' } },
      { selector: 'node.scaffold',  style: { 'shape': 'hexagon',         'background-color': '#9B59B6', 'width': 30, 'height': 30 } },
      { selector: 'node.author',    style: { 'shape': 'round-rectangle', 'background-color': '#95A5A6', 'width': 22, 'height': 22 } },
      { selector: 'node.method',    style: { 'shape': 'round-rectangle', 'background-color': '#E67E22', 'width': 26, 'height': 26 } },
      { selector: 'node.disease',   style: { 'shape': 'star',            'background-color': '#E91E63', 'width': 36, 'height': 36 } },
      { selector: 'node.resistance', style: { 'shape': 'octagon',        'background-color': '#795548', 'width': 28, 'height': 28 } },
      { selector: 'node.patent',    style: { 'shape': 'round-rectangle', 'background-color': '#607D8B', 'width': 26, 'height': 26 } },
      {
        selector: 'edge',
        style: {
          'label': 'data(label)',
          'font-size': 7,
          'color': '#9a9c9f',
          'text-rotation': 'autorotate',
          'curve-style': 'bezier',
          'target-arrow-shape': 'triangle',
          'arrow-scale': 0.6,
          'line-color': 'data(lineColor)',
          'target-arrow-color': 'data(lineColor)',
          'width': 'data(lineWidth)',
          'opacity': 0.7,
        }
      },
      { selector: 'edge.scaffold',       style: { 'line-style': 'dashed' } },
      { selector: 'edge.paper_compound', style: { 'line-style': 'dashed', 'opacity': 0.5 } },
      { selector: 'edge.paper_method',  style: { 'line-style': 'dotted', 'opacity': 0.6 } },
      { selector: 'edge.target_disease', style: { 'width': 2, 'line-color': '#E91E63', 'target-arrow-color': '#E91E63' } },
      { selector: 'edge.compound_disease', style: { 'width': 1.5, 'line-color': '#E91E63', 'target-arrow-color': '#E91E63' } },
      { selector: 'edge.paper_disease', style: { 'width': 1, 'line-color': '#E91E63', 'target-arrow-color': '#E91E63' } },
      { selector: 'edge.resistance_target', style: { 'width': 1.5, 'line-color': '#795548', 'target-arrow-color': '#795548' } },
      { selector: 'edge.resistance_compound', style: { 'width': 1.5, 'line-color': '#795548', 'target-arrow-color': '#795548' } },
      { selector: 'edge.paper_patent', style: { 'width': 1, 'line-color': '#607D8B', 'target-arrow-color': '#607D8B' } },
      { selector: 'edge.patent_compound', style: { 'width': 1, 'line-color': '#607D8B', 'target-arrow-color': '#607D8B' } },
      {
        selector: 'node:selected',
        style: { 'border-width': 3, 'border-color': '#F39C12', 'background-color': '#F39C12' }
      },
      {
        selector: 'edge:selected',
        style: { 'line-color': '#F39C12', 'target-arrow-color': '#F39C12', 'width': 3, 'opacity': 1 }
      },
    ],
    layout: {
      name: 'cose',
      idealEdgeLength: 150,
      nodeOverlap: 30,
      refresh: 20,
      fit: true,
      padding: 50,
      randomize: true,
      componentSpacing: 100,
      nodeRepulsion: 8000,
      edgeElasticity: 100,
      nestingFactor: 5,
      gravity: 0.15,
      numIter: 2000,
      animate: true,
      animationDuration: 500,
    },
    minZoom: 0.2,
    maxZoom: 4,
    wheelSensitivity: 0.3,
  });

  // Click node → show details
  _cy.on('tap', 'node', (e) => showNodeDetail(e.target.data()));

  // Click background → hide details
  _cy.on('tap', (e) => {
    if (e.target === _cy) hideNodeDetail();
  });
}

function _edgeColor(type) {
  const m = {
    activity: '#2ECC71', scaffold: '#9B59B6',
    paper_target: '#3498DB', paper_compound: '#3498DB',
    paper_method: '#E67E22',
    target_disease: '#E91E63', compound_disease: '#E91E63', paper_disease: '#E91E63',
    resistance_target: '#795548', resistance_compound: '#795548',
    paper_patent: '#607D8B', patent_compound: '#607D8B',
  };
  return m[type] || '#ABB2B9';
}

function _edgeWidth(type) {
  const m = {
    activity: 2, scaffold: 1.5, paper_target: 1.5, paper_compound: 1, paper_method: 1,
    target_disease: 2, compound_disease: 1.5, paper_disease: 1,
    resistance_target: 1.5, resistance_compound: 1.5,
    paper_patent: 1, patent_compound: 1,
  };
  return m[type] || 1;
}

// ===================== Node Detail =====================
function showNodeDetail(d) {
  const panel = $('#detail-panel');
  const content = $('#detail-content');
  panel.style.display = 'block';

  let html = `<div class="detail-row"><div class="detail-label">类型</div><div class="detail-value">${esc(d.type)}</div></div>`;
  html += `<div class="detail-row"><div class="detail-label">名称</div><div class="detail-value">${esc(d.label)}</div></div>`;

  if (d.smiles) {
    html += `<div class="detail-row"><div class="detail-label">SMILES</div><div class="detail-smiles">${esc(d.smiles)}</div></div>`;
  }
  if (d.mw) {
    html += `<div class="detail-row"><div class="detail-label">分子量</div><div class="detail-value">${d.mw}</div></div>`;
  }
  if (d.uniprot_id) {
    html += `<div class="detail-row"><div class="detail-label">UniProt</div><div class="detail-value">${esc(d.uniprot_id)}</div></div>`;
  }
  if (d.protein_family) {
    html += `<div class="detail-row"><div class="detail-label">蛋白家族</div><div class="detail-value">${esc(d.protein_family)}</div></div>`;
  }
  if (d.year) {
    html += `<div class="detail-row"><div class="detail-label">年份</div><div class="detail-value">${d.year}</div></div>`;
  }
  if (d.full_title) {
    html += `<div class="detail-row"><div class="detail-label">完整标题</div><div class="detail-value">${esc(d.full_title)}</div></div>`;
  }
  if (d.compound_count) {
    html += `<div class="detail-row"><div class="detail-label">化合物数</div><div class="detail-value">${d.compound_count}</div></div>`;
  }
  if (d.category) {
    html += `<div class="detail-row"><div class="detail-label">类别</div><div class="detail-value">${esc(d.category)}</div></div>`;
  }
  if (d.disease_type) {
    html += `<div class="detail-row"><div class="detail-label">疾病类型</div><div class="detail-value">${esc(d.disease_type)}</div></div>`;
  }
  if (d.mechanism) {
    html += `<div class="detail-row"><div class="detail-label">耐药机制</div><div class="detail-value">${esc(d.mechanism)}</div></div>`;
  }
  if (d.title) {
    html += `<div class="detail-row"><div class="detail-label">专利标题</div><div class="detail-value">${esc(d.title)}</div></div>`;
  }
  if (d.assignee) {
    html += `<div class="detail-row"><div class="detail-label">专利权人</div><div class="detail-value">${esc(d.assignee)}</div></div>`;
  }

  content.innerHTML = html;
}

function hideNodeDetail() {
  $('#detail-panel').style.display = 'none';
}

// ===================== Timeline =====================
async function renderTimeline(target) {
  const container = $('#timeline-container');
  if (!target) {
    container.innerHTML = '<div style="color:var(--text-muted);font-size:12px">选择靶点查看时间线</div>';
    return;
  }

  try {
    const resp = await fetch(`/api/graph/timeline?target=${encodeURIComponent(target)}`);
    const data = await resp.json();

    if (!data.years || !data.years.length) {
      container.innerHTML = '<div style="color:var(--text-muted);font-size:12px">暂无时间线数据</div>';
      return;
    }

    const maxPapers = Math.max(...data.years.map(y => y.papers || 0), 1);
    container.innerHTML = data.years.map(y => {
      const pct = Math.round(((y.papers || 0) / maxPapers) * 100);
      return `<div class="timeline-bar" data-year="${y.year}">
        <span class="timeline-year">${y.year}</span>
        <div class="timeline-fill" style="width:${pct}%"></div>
        <span class="timeline-count">${y.papers}篇 / ${y.compounds}个</span>
      </div>`;
    }).join('');
  } catch(e) {
    container.innerHTML = '<div style="color:var(--red);font-size:12px">加载失败</div>';
  }
}

// ===================== Layout =====================
function runLayout() {
  if (!_cy) return;
  _cy.layout({
    name: 'cose',
    idealEdgeLength: 100,
    nodeOverlap: 20,
    fit: true,
    padding: 30,
    animate: true,
    animationDuration: 500,
    gravity: 0.25,
    numIter: 1500,
  }).run();
}

// ===================== Export =====================
function exportImage() {
  if (!_cy) return;
  const png = _cy.png({ bg: '#faf8f5', full: true, scale: 2 });
  const a = document.createElement('a');
  a.href = png;
  a.download = 'knowledge_graph.png';
  a.click();
}

// ===================== Utils =====================
function esc(s) {
  if (!s) return '';
  const d = document.createElement('div');
  d.textContent = String(s);
  return d.innerHTML;
}

// ===================== Start =====================
document.addEventListener('DOMContentLoaded', init);
})();
