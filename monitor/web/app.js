(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  function markNavigation() {
    for(const link of document.querySelectorAll('.nav-link')) {
      const active=link.hash===(location.hash || '#main');
      link.classList.toggle('active',active);
      if(active)link.setAttribute('aria-current','location');else link.removeAttribute('aria-current');
    }
  }
  window.addEventListener('hashchange',markNavigation);
  markNavigation();
  const numeric = value => typeof value === 'number' && Number.isFinite(value);
  const integer = value => numeric(value) ? new Intl.NumberFormat('zh-CN', {maximumFractionDigits:0}).format(value) : '—';
  function bytes(value, rate = false) {
    if (!numeric(value) || value < 0) return {value:'—', unit:rate ? 'B/s' : 'B'};
    const units = rate ? ['B/s','KiB/s','MiB/s','GiB/s','TiB/s'] : ['B','KiB','MiB','GiB','TiB'];
    let index = 0;
    while (value >= 1024 && index < units.length - 1) { value /= 1024; index++; }
    return {value:value.toFixed(index ? 2 : 0), unit:units[index]};
  }
  const formatBytes = (value, rate = false) => { const result = bytes(value, rate); return `${result.value} ${result.unit}`; };
  const timeFormatter = new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai', hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
  const dateFormatter = new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai', year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
  const time = value => numeric(value) ? timeFormatter.format(new Date(value*1000)) : '—';
  function duration(value) {
    if (!numeric(value) || value < 0) return '—';
    const days = Math.floor(value/86400), hours = Math.floor(value%86400/3600), minutes = Math.floor(value%3600/60);
    return days ? `${days}天 ${hours}小时` : hours ? `${hours}小时 ${minutes}分` : `${minutes}分钟`;
  }
  function node(tag, text, className) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (className) el.className = className;
    return el;
  }
  function pill(text, state = '') {
    const el = node('span', undefined, `status-pill ${state}`);
    el.append(node('i', undefined, `dot ${state}`), document.createTextNode(text));
    return el;
  }
  function render(data) {
    const summary = data.summary || {};
    for (const key of ['up','down']) {
      const rate = bytes(summary[`${key}_bps`], true);
      $(`${key}-value`).textContent = rate.value;
      $(`${key}-unit`).textContent = rate.unit;
      $(`today-${key}`).textContent = formatBytes(summary[`today_${key}`]);
    }
    $('coverage-note').textContent = `仅含已观测的流量增量，非全天流量；重启后保留历史记录。${summary.today_incomplete ? '含未采集区间，今日数据不完整。' : '跨日按北京时间统计。'}${numeric(summary.coverage_started_at) ? ` 今日统计覆盖起点 ${dateFormatter.format(new Date(summary.coverage_started_at*1000))}。` : ''}`;
    $('sessions-value').textContent = integer(summary.sessions);
    $('streams-value').textContent = integer(summary.streams);
    const healthy = summary.health === 'ok';
    $('health-status').replaceChildren(node('i', undefined, `dot ${healthy ? '' : 'warning'}`), document.createTextNode(healthy ? '本机服务正常' : '需要关注'));
    $('freshness').dataset.state = 'fresh';
    $('freshness').textContent = `更新于 ${time(data.generated_at)} · ${numeric(data.interval_seconds) ? data.interval_seconds : '—'} 秒采样`;
    $('collection-note').textContent = `本轮采集进程启动：${numeric(data.started_at) ? dateFormatter.format(new Date(data.started_at*1000)) : '—'}（北京时间）`;
    renderHost(data.host || {});
    renderLines(Array.isArray(data.lines) ? data.lines : []);
    renderServices(Array.isArray(data.services) ? data.services : []);
    renderDaily(data.daily);
    chartHistory = data.history || {};
    sampleInterval=numeric(data.interval_seconds) && data.interval_seconds>0 ? data.interval_seconds : 5;
    drawChart();
  }
  function renderDaily(daily) {
    const list=$('daily-list');
    if(!daily || daily.coverage!=='observed' || !Array.isArray(daily.days)){list.replaceChildren(node('p','后端尚未提供每日历史；今日已采集量见上方。','chart-empty'));return;}
    const days=daily.days.filter(day=>day && /^\d{4}-\d{2}-\d{2}$/.test(day.day)).slice().sort((a,b)=>b.day.localeCompare(a.day));
    if(!days.length){list.replaceChildren(node('p','暂无已观测日记录 · 等待真实采集','chart-empty'));return;}
    const max=Math.max(1,...days.map(day=>numeric(day.up)&&numeric(day.down)?day.up+day.down:0));
    list.replaceChildren(...days.map(day=>{
      const row=node('article',undefined,'daily-row');row.dataset.day=day.day;
      const date=node('div',undefined,'daily-date');date.append(node('strong',day.day),node('span',!numeric(day.intervals) || day.intervals<=0 ? '尚无有效增量 · 非全天' : day.incomplete ? '含缺口 · 非全天' : '已观测区间 · 非全天','cell-sub'));
      const bar=node('div',undefined,'daily-bar');bar.setAttribute('aria-hidden','true');
      for(const key of ['down','up']) {const fill=node('div',undefined,`daily-fill ${key}`);fill.style.width=`${numeric(day[key]) ? Math.max(0,day[key])/max*100 : 0}%`;bar.append(fill);}
      const values=node('div',undefined,'daily-values');values.append(node('span',`↓ ${formatBytes(day.intervals>0?day.down:null)}`,'down-text'),node('span',`↑ ${formatBytes(day.intervals>0?day.up:null)}`,'up-text'));
      const coverage=node('p',`观测区间数 ${integer(day.intervals)} · 起点 ${numeric(day.started_at)?dateFormatter.format(new Date(day.started_at*1000)):'未知'}（北京时间）`,'daily-coverage');
      row.append(date,bar,values,coverage);return row;
    }));
  }
  function renderHost(host) {
    const unavailable = host.ok === false;
    const hostName = host.name;
    if (unavailable) host = {};
    $('host-name').textContent = `${hostName || '—'}${unavailable ? ' · 采样不可用' : ''}`;
    $('host-load').textContent = numeric(host.load1) ? host.load1.toFixed(2) : '—';
    $('host-uptime').textContent = duration(host.uptime_seconds);
    const resources = [
      {label:'CPU', percent:host.cpu_percent, detail:'处理器使用率'},
      {label:'内存', percent:numeric(host.mem_used) && numeric(host.mem_total) && host.mem_total > 0 ? host.mem_used/host.mem_total*100 : null, detail:`${formatBytes(host.mem_used)} / ${formatBytes(host.mem_total)}`},
      {label:'磁盘', percent:numeric(host.disk_used) && numeric(host.disk_total) && host.disk_total > 0 ? host.disk_used/host.disk_total*100 : null, detail:`${formatBytes(host.disk_used)} / ${formatBytes(host.disk_total)}`}
    ];
    $('host-resources').replaceChildren(...resources.map(resource => {
      const box=node('div',undefined,'resource'), heading=node('div',undefined,'resource-heading');
      heading.append(node('span',resource.label),node('strong',numeric(resource.percent)?`${resource.percent.toFixed(1)}%`:'—'));
      const track=node('div',undefined,'resource-track'), fill=node('div',undefined,'resource-fill');
      fill.style.width=`${numeric(resource.percent)?Math.max(0,Math.min(100,resource.percent)):0}%`;
      track.append(fill);box.append(heading,track,node('div',resource.detail,'resource-detail'));return box;
    }));
  }
  function renderLines(lines) {
    $('lines').replaceChildren(...lines.map(line=>{
      const box=node('article',undefined,'panel line-card');box.dataset.line=line.id;
      const top=node('div',undefined,'line-top'), identity=node('div',undefined,'line-identity'), title=node('div');
      title.append(node('h3',line.name || '未命名线路','line-name'),node('div',line.hostname || '—','line-host'));
      identity.append(node('div',line.id==='cdn'?'◇':'↗','line-icon'),title);
      const available = line.ok === true;
      top.append(identity,pill(!available ? '不可用' : line.ready === true ? '本机就绪' : '未就绪', !available ? 'bad' : line.ready === true ? '' : 'warning'));
      const metrics=node('dl',undefined,'line-metrics');
      for (const [label,value,className] of [['↓ 下行',formatBytes(line.down_bps,true),'down-text'],['↑ 上行',formatBytes(line.up_bps,true),'up-text'],['会话',integer(line.sessions),''],['流连接',integer(line.streams),'']]) {
        const item=node('div');item.append(node('dt',label),node('dd',available ? value : '—',className));metrics.append(item);
      }
      const foot=node('div',undefined,'line-footer');
      foot.append(node('span',available ? `进程累计 ↓ ${formatBytes(line.down_total)} · ↑ ${formatBytes(line.up_total)}` : '进程累计 —'),node('span',`异常事件 ${available ? integer(line.errors_total) : '—'}`));
      box.append(top,metrics,foot,node('div',available ? `运行 ${duration(line.uptime_seconds)} · 排队 ${formatBytes(line.pending_bytes)}${line.reset ? ' · 检测到进程重启，累计已重置' : ''}` : '线路采样不可用，请检查服务状态。','line-detail'));
      return box;
    }));
  }
  function renderServices(services) {
    $('services').tBodies[0].replaceChildren(...services.map(service=>{
      const tr=node('tr');
      tr.append(node('td',service.id));
      const status=node('td');status.append(pill(service.status==='active'?'运行中':service.status || '未知',service.status==='active'?'':'warning'));tr.append(status);
      for (const [label,value] of [['PID',integer(service.pid)],['重启次数',integer(service.restarts)],['运行时间',duration(service.uptime_seconds)]]) {
        const td=node('td',value);td.dataset.label=label;tr.append(td);
      }
      return tr;
    }));
  }
  let chartHistory = {}, sampleInterval=5;
  function svgNode(tag, attributes = {}, text) {
    const element = document.createElementNS('http://www.w3.org/2000/svg',tag);
    for (const [key,value] of Object.entries(attributes)) element.setAttribute(key,String(value));
    if (text !== undefined) element.textContent = text;
    return element;
  }
  function drawChart() {
    if(chartHistory===null){$('chart').replaceChildren(node('div','正在读取所选时间范围…','chart-empty'));return;}
    const selectedLine=$('trend-line').value;
    $('chart').dataset.line=selectedLine;
    const history=selectedLine==='all' ? chartHistory : chartHistory.lines?.[selectedLine];
    if(!history){$('chart').replaceChildren(node('div','暂无独立线路历史 · 等待后端采集后显示','chart-empty'));$('chart-unit').textContent='B/s';return;}
    const points = (Array.isArray(history.points) ? history.points : []).filter(p=>p && numeric(p.ts)).slice().sort((a,b)=>a.ts-b.ts);
    const valid = p => p.valid === true && numeric(p.up_bps) && p.up_bps >= 0 && numeric(p.down_bps) && p.down_bps >= 0;
    if (!points.some(valid)) {
      $('chart').replaceChildren(node('div','正在积累采样数据 · 有真实记录后显示趋势','chart-empty'));
      $('chart-unit').textContent = 'B/s';
      return;
    }
    const width=Math.max(280,$('chart').clientWidth), height=205, left=46, right=14, top=20, bottom=37;
    const plotWidth=width-left-right, plotHeight=height-top-bottom;
    const max=Math.max(1,...points.filter(valid).flatMap(p=>[p.up_bps,p.down_bps]))*1.15;
    const unit = bytes(max,true).unit, divisor=1024**['B/s','KiB/s','MiB/s','GiB/s','TiB/s'].indexOf(unit);
    $('chart-unit').textContent=unit;
    const first=points[0].ts,last=points[points.length-1].ts;
    const x=ts=>left+(last === first ? 0.5 : (ts-first)/(last-first))*plotWidth;
    const y=value=>top+plotHeight-value/max*plotHeight;
    const svg=svgNode('svg',{viewBox:`0 0 ${width} ${height}`,role:'img','aria-label':`上下行传输速率，单位 ${unit}，北京时间；缺失采样处断开`});
    const defs=svgNode('defs');
    for (const [key,color] of [['down','var(--teal)'],['up','var(--blue)']]) {
      const gradient=svgNode('linearGradient',{id:`area-${key}`,x1:0,y1:0,x2:0,y2:1});
      gradient.append(svgNode('stop',{offset:'0%','stop-color':color,'stop-opacity':key==='down'?.18:.08}),svgNode('stop',{offset:'100%','stop-color':color,'stop-opacity':0}));defs.append(gradient);
    }
    svg.append(defs);
    for(let i=0;i<4;i++) {
      const yy=top+i*plotHeight/3;
      svg.append(svgNode('line',{x1:left,y1:yy,x2:width-right,y2:yy,stroke:'var(--line)','stroke-width':.7,'stroke-dasharray':'3 5'}));
      svg.append(svgNode('text',{x:left-10,y:yy+3,fill:'var(--muted)','font-size':11,'text-anchor':'end'},(max*(1-i/3)/divisor).toFixed(unit==='B/s'?0:1)));
    }
    const clock=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hour12:false});
    for(let i=0;i<4;i++) {
      const ts=first+(last-first)*i/3;
      svg.append(svgNode('text',{x:left+plotWidth*i/3,y:height-18,fill:'var(--muted)','font-size':11,'text-anchor':i===0?'start':i===3?'end':'middle'},clock.format(new Date(ts*1000))));
    }
    svg.append(svgNode('text',{x:width-right,y:height-2,fill:'var(--muted)','font-size':11,'text-anchor':'end'},'北京时间'));
    const intervals=points.slice(1).map((point,index)=>point.ts-points[index].ts).filter(interval=>interval>0).sort((a,b)=>a-b);
    const cadence=intervals[Math.floor(intervals.length/2)] || sampleInterval;
    const gapLimit=Math.max(30,sampleInterval*3,Math.min(cadence,({'1h':3600,'6h':21600,'24h':86400}[selectedWindow]/60))*3);
    const segments=[]; let current=[];
    for (const point of points) {
      const previous=current[current.length-1];
      if (!valid(point) || (previous && point.ts-previous.ts>gapLimit)) {
        if(current.length) segments.push(current);current=[];
      }
      if(valid(point)) current.push(point);
    }
    if(current.length) segments.push(current);
    for(const [key,color] of [['down','var(--teal)'],['up','var(--blue)']]) for(const segment of segments) {
      const coordinates=segment.map(p=>`${x(p.ts).toFixed(2)},${y(p[`${key}_bps`]).toFixed(2)}`);
      const d=`M${coordinates.join(' L')}`;
      svg.append(svgNode('path',{d:`${d} L${x(segment[segment.length-1].ts).toFixed(2)},${top+plotHeight} L${x(segment[0].ts).toFixed(2)},${top+plotHeight} Z`,fill:`url(#area-${key})`}));
      svg.append(svgNode('path',{d,fill:'none',stroke:color,'stroke-width':key==='down'?1.8:1.3,'stroke-linejoin':'round','stroke-linecap':'round','data-series':key}));
      if(segment.length===1) svg.append(svgNode('circle',{cx:x(segment[0].ts),cy:y(segment[0][`${key}_bps`]),r:3,fill:color}));
    }
    $('chart').replaceChildren(svg);
  }
  window.addEventListener('resize',drawChart);
  $('trend-line').addEventListener('change',drawChart);
  function showError(message) {
    $('freshness').dataset.state = 'stale';
    $('freshness').textContent = '数据已过期 · 等待恢复';
    $('alert-message').textContent = message;
    $('alert').hidden = false;
    $('health-status').replaceChildren(node('i',undefined,'dot warning'),document.createTextNode('数据过期'));
  }
  let connectionData = null, visibleConnections=[], connectionFailed=false, connectionRequest=null, leaving=false;
  function expireSession() { leaving=true;connectionData=null;visibleConnections=[];$('connections-table').tBodies[0].replaceChildren();location.replace('./auth.html'); }
  for(const id of ['connection-line','connection-sort','reveal-ip']) $(id).addEventListener('change',()=>{if(connectionData)renderConnections(connectionData);});
  $('connection-search').addEventListener('input',()=>{if(connectionData)renderConnections(connectionData);});
  function csvCell(value) {
    let text=String(value ?? '');
    if (/^[\s]*[=+@-]/.test(text) || /^[\t\r\n]/.test(text)) text="'"+text;
    return '"'+text.replaceAll('"','""')+'"';
  }
  $('export-connections').addEventListener('click',()=>{
    if(!visibleConnections.length) return;
    const rows=[['来源地址','来源类型','配置','线路','传输方式','创建时间（北京时间）','最近活动（北京时间）','连接秒数','空闲秒数','流连接','上行字节','下行字节','上行 B/s','下行 B/s','排队字节'],...visibleConnections.map(item=>[displayedIP(item),sourceLabel(item),item.profile,lineLabel(item.line),item.carrier,numeric(item.created_at)?dateFormatter.format(new Date(item.created_at*1000)):'',numeric(item.last_activity_at)?dateFormatter.format(new Date(item.last_activity_at*1000)):'',item.duration_seconds,item.idle_seconds,item.streams,item.bytes_up,item.bytes_down,item.up_bps,item.down_bps,item.pending_bytes])];
    const url=URL.createObjectURL(new Blob(['\uFEFF'+rows.map(row=>row.map(csvCell).join(',')).join('\r\n')],{type:'text/csv;charset=utf-8'}));
    const link=node('a');link.href=url;link.download='tproxy-connections.csv';document.body.append(link);link.click();link.remove();
    window.setTimeout(()=>URL.revokeObjectURL(url),1000);
  });
  function sourceLabel(item) { return item.source_kind === 'cdn_peer' ? 'CDN 回源地址（非用户 IP）' : '客户端来源（非用户人数）'; }
  function lineLabel(id) { return id === 'direct' ? '直连' : id === 'cdn' ? 'CDN' : '未知线路'; }
  function sourceIP(value) {
    if (typeof value !== 'string' || value.length > 45) return null;
    if (/^(?:\d{1,3}\.){3}\d{1,3}$/.test(value) && value.split('.').every(v=>Number(v)<=255)) return value;
    if (value.includes(':') && /^[0-9a-fA-F:.]+$/.test(value)) {
      try { new URL(`http://[${value}]/`); return value; } catch { return null; }
    }
    return null;
  }
  function displayedIP(item) {
    const ip=sourceIP(item.source_ip);
    if (!ip) return '地址无效 / 未提供';
    if ($('reveal-ip').checked) return ip;
    return ip.includes(':') ? `${ip.split(':')[0]}:••••:••••` : `${ip.split('.').slice(0,2).join('.')}.•••.•••`;
  }
  function renderConnections(data) {
    const openRows=new Set(Array.from($('connections-table').querySelectorAll('tr[data-id]')).filter(row=>row.querySelector('details')?.open).map(row=>row.dataset.id));
    const focusedRow=document.activeElement?.closest('#connections-table tr[data-id]');
    const focusedID=focusedRow?.dataset.id;
    const wasSummary=document.activeElement?.tagName==='SUMMARY';
    connectionData = data;
    const available=data.available===true;
    const lines=Array.isArray(data.lines) ? data.lines.filter(line=>line && typeof line==='object') : [];
    const stale=data.stale===true || !numeric(data.generated_at) || Date.now()/1000-data.generated_at>20;
    const partial=lines.some(line=>line.available!==true || line.truncated===true);
    const incomplete=connectionFailed || !available || partial;
    $('connections-result-warning').hidden=!incomplete;
    $('export-warning').hidden=!incomplete;
    $('privacy-note').textContent=$('reveal-ip').checked ? '当前导出：完整IP。CSV 会包含完整来源地址，请注意截图及文件分享隐私。' : '当前导出：脱敏IP。显示完整地址前，请留意截图隐私；导出仅含当前可见行。';
    $('connections').dataset.state=connectionFailed ? 'error' : !available ? 'unavailable' : stale ? 'stale' : partial ? 'partial' : 'fresh';
    $('connections-summary').textContent=available ? `${integer(data.summary?.sessions)} 个会话 · ${integer(data.summary?.sources)} 个来源（不是用户人数）` : '连接明细暂不可用';
    $('connection-lines').replaceChildren(...lines.map(line=>node('span',line.available ? `${lineLabel(line.id)} · ${integer(line.total)} 个会话${line.truncated ? ` · ${lineLabel(line.id)}明细已截断` : ''}` : `${lineLabel(line.id)} 连接明细不可用`,'quiet-tag')));
    const query=$('connection-search').value.toLocaleLowerCase();
    const filter=$('connection-line').value;
    const allItems=available && Array.isArray(data.items) ? data.items.filter(item=>item && typeof item==='object') : [];
    const items=allItems.filter(item=>(filter==='all'||item.line===filter) && (!query || (sourceIP(item.source_ip)||'').toLocaleLowerCase().includes(query) || String(item.profile||'').toLocaleLowerCase().includes(query)));
    const sort=$('connection-sort').value;
    const sortValue=item=>sort==='newest' ? item.created_at : sort==='duration' ? item.duration_seconds : (numeric(item.bytes_up) && numeric(item.bytes_down) ? item.bytes_up+item.bytes_down : null);
    items.sort((a,b)=>(numeric(sortValue(b))?sortValue(b):-1)-(numeric(sortValue(a))?sortValue(a):-1));
    visibleConnections=items;
    $('export-connections').disabled=!items.length;
    $('connections-state').textContent=connectionFailed ? '连接明细更新失败 · 下方为上次快照，不影响运行指标，请刷新重试。' : !available ? '无法读取连接数据，请稍后刷新。' : stale ? `连接数据已过期 · 最后采样 ${time(data.generated_at)}，不是当前连接状态。` : `更新于 ${time(data.generated_at)} · 当前显示 ${items.length} / 已返回 ${allItems.length} 行${partial ? ' · 部分线路不可用或列表截断' : ''}`;
    const rows=items.map(item=>{
      const row=node('tr');row.dataset.id=String(item.id ?? '');
      const source=node('td');source.append(node('strong',displayedIP(item),'source-address'),node('span',item.profile || '未提供配置','cell-sub'),node('span',sourceLabel(item),'cell-sub'));
      const detail=node('details',undefined,'connection-detail'), toggle=node('summary','更多详情');
      detail.open=openRows.has(row.dataset.id);
      detail.append(toggle);
      for(const value of [`传输方式 ${item.carrier || '未提供'}`,`创建 ${numeric(item.created_at)?dateFormatter.format(new Date(item.created_at*1000)):'—'}（北京时间）`,`最近活动 ${numeric(item.last_activity_at)?dateFormatter.format(new Date(item.last_activity_at*1000)):'—'}（北京时间）`,`排队 ${formatBytes(item.pending_bytes)}`])detail.append(node('p',value));
      source.append(detail);
      row.append(source);
      for(const [label,value] of [['线路',lineLabel(item.line)],['传输速率',`↓ ${formatBytes(item.down_bps,true)} / ↑ ${formatBytes(item.up_bps,true)}`],['累计流量',`↓ ${formatBytes(item.bytes_down)} / ↑ ${formatBytes(item.bytes_up)}`],['连接时长',duration(item.duration_seconds)],['活动',`${integer(item.streams)} 条流 · 空闲 ${integer(item.idle_seconds)} 秒`]]) {
        const td=node('td');td.dataset.label=label;
        if(label==='传输速率' || label==='累计流量') {
          const rate=label==='传输速率';
          td.append(node('span',`↓ ${formatBytes(item[rate?'down_bps':'bytes_down'],rate)}`,'connection-amount down-text'),node('span',' / ','connection-separator'),node('span',`↑ ${formatBytes(item[rate?'up_bps':'bytes_up'],rate)}`,'connection-amount up-text'));
        } else td.textContent=value;
        row.append(td);
      }
      return row;
    });
    if(!rows.length){const row=node('tr'),cell=node('td',available ? (allItems.length ? '没有匹配结果，请调整线路或搜索条件。' : '当前没有活动会话') : '连接数据不可用');cell.colSpan=6;row.append(cell);rows.push(row);}
    $('connections-table').tBodies[0].replaceChildren(...rows);
    if(wasSummary && focusedID!==undefined){const row=rows.find(row=>row.dataset.id===focusedID);row?.querySelector('summary')?.focus({preventScroll:true});}
  }
  async function refreshConnections() {
    if (connectionRequest || leaving || document.hidden) return;
    const controller=new AbortController();connectionRequest=controller;
    const timer=window.setTimeout(()=>controller.abort(),8000);
    try {
      const response=await fetch('./api/connections',{credentials:'same-origin',cache:'no-store',signal:controller.signal});
      if(leaving || controller.signal.aborted) return;
      if(response.status===401 || response.status===403){expireSession();return;}
      if(!response.ok) throw new Error();
      const data=await response.json();
      if(leaving || controller.signal.aborted) return;
      if(!data || typeof data!=='object' || Array.isArray(data)) throw new Error();
      connectionFailed=false;
      renderConnections(data);
    } catch {
      if(leaving || document.hidden) return;
      connectionFailed=true;
      if(connectionData) renderConnections(connectionData);
      else { $('connections-result-warning').hidden=false;$('export-warning').hidden=false;$('connections').dataset.state='error';$('connections-state').textContent='连接明细更新失败 · 不影响运行指标，请刷新重试。'; }
    } finally {window.clearTimeout(timer);if(connectionRequest===controller)connectionRequest=null;}
  }
  let selectedWindow = '1h', activeRequest = null, queuedRefresh = false, lastGenerated = null, backendStale = false;
  function checkAge() {
    if(leaving)return;
    if(connectionData && !connectionFailed && connectionData.available===true && (connectionData.stale===true || !numeric(connectionData.generated_at) || Date.now()/1000-connectionData.generated_at>20) && $('connections').dataset.state!=='stale')renderConnections(connectionData);
    if (backendStale || (lastGenerated !== null && (!numeric(lastGenerated) || Date.now()/1000-lastGenerated > 20))) {
      showError(`采集已停止或延迟，数据已过期。最后采样 ${time(lastGenerated)}（北京时间），可重试检查恢复。`);
    }
  }
  window.setInterval(checkAge,1000);
  let pollTimer = null;
  function schedule() {
    window.clearTimeout(pollTimer);
    if (!leaving && $('auto-refresh').checked && !document.hidden) pollTimer = window.setTimeout(refresh,5000);
  }
  async function refresh() {
    window.clearTimeout(pollTimer);
    if (document.hidden) return;
    if (leaving) return;
    if (activeRequest) { queuedRefresh = true; return; }
    refreshConnections();
    const controller = new AbortController();
    const request = {controller, window:selectedWindow, timedOut:false};
    const timeout = window.setTimeout(()=>{request.timedOut=true;controller.abort();},8000);
    activeRequest = request;
    $('refresh').disabled = true;
    $('retry').disabled = true;
    try {
      const response = await fetch(`./api/stats?window=${request.window}`, {credentials:'same-origin', cache:'no-store', signal:controller.signal});
      if (leaving || controller.signal.aborted || request.window !== selectedWindow) return;
      if (response.status === 401 || response.status === 403) {
        expireSession();
        return;
      }
      if (!response.ok) throw new Error('network');
      const data = await response.json();
      if (leaving || controller.signal.aborted || request.window !== selectedWindow) return;
      render(data);
      backendStale = data.stale === true || !numeric(data.generated_at);
      lastGenerated = backendStale && numeric(data.last_success_at) ? data.last_success_at : data.generated_at;
      $('alert').hidden = true;
      checkAge();
    } catch {
      if (!leaving && request.window === selectedWindow && !document.hidden) {
        if (request.timedOut) showError('数据请求超时，上一份数据已过期。请重试。');
        else if (!controller.signal.aborted) showError('无法更新运行数据，上一份数据已过期。请检查连接后重试。');
      }
    } finally {
      window.clearTimeout(timeout);
      activeRequest = null;
      $('refresh').disabled = false;
      $('retry').disabled = false;
      if (queuedRefresh) { queuedRefresh = false; refresh(); }
      else schedule();
    }
  }
  for (const button of document.querySelectorAll('[data-window]')) button.addEventListener('click',()=>{
    if (button.dataset.window === selectedWindow) return;
    selectedWindow = button.dataset.window;
    chartHistory=null;
    for(const item of document.querySelectorAll('[data-window]')) item.setAttribute('aria-pressed',String(item === button));
    $('chart').replaceChildren(node('div','正在读取所选时间范围…','chart-empty'));
    if (activeRequest) activeRequest.controller.abort();
    refresh();
  });
  $('auto-refresh').addEventListener('change',()=>{
    if ($('auto-refresh').checked) refresh();
    else window.clearTimeout(pollTimer);
  });
  document.addEventListener('visibilitychange',()=>{
    if (document.hidden) {
      window.clearTimeout(pollTimer);
      queuedRefresh = false;
      if (activeRequest) activeRequest.controller.abort();
      if(connectionRequest)connectionRequest.abort();
    } else {
      checkAge();
      refresh();
    }
  });
  window.addEventListener('pagehide',()=>{
    leaving=true;window.clearTimeout(pollTimer);queuedRefresh=false;
    if(activeRequest)activeRequest.controller.abort();if(connectionRequest)connectionRequest.abort();
    connectionData=null;visibleConnections=[];$('connections-table').tBodies[0].replaceChildren();$('reveal-ip').checked=false;
    $('connections').dataset.state='loading';$('export-connections').disabled=true;
  });
  window.addEventListener('pageshow',event=>{if(event.persisted){leaving=false;refresh();}});
  $('refresh').addEventListener('click',refresh);
  $('retry').addEventListener('click',refresh);
  refresh();
})();
