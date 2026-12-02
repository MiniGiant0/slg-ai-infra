/* SAI 方案页主题脚本：唯一源。由 theme.py 内联进各页，勿在页内改。只在浏览时生效，不影响 md 导出。 */
(function(){
  var art=document.querySelector("article")||document.body;
  // 1 页签与子页签
  function bind(bar,panel){
    var btns=document.querySelectorAll(bar+" button"); if(!btns.length)return;
    function show(id){btns.forEach(function(x){x.classList.toggle("on",x.dataset.for===id)});document.querySelectorAll(panel).forEach(function(t){t.hidden=t.id!==id});toc();}
    btns.forEach(function(b){b.addEventListener("click",function(){show(b.dataset.for)})});
    var on=document.querySelector(bar+" button.on")||btns[0]; show(on.dataset.for);
  }
  // 2 可折叠的节：h3 先分组，再 h2 分组（同一父元素内的兄弟节点）
  function fold(tag,stop){
    art.querySelectorAll(tag).forEach(function(h){
      if(h.closest(".fold-b")&&tag==="h2")return;
      var body=document.createElement("div");body.className="fold-b";
      var n=h.nextSibling;
      while(n&&!(n.nodeType===1&&stop.indexOf(n.tagName)>=0)){var nx=n.nextSibling;body.appendChild(n);n=nx;}
      h.after(body);h.classList.add("fold-h");
      h.addEventListener("click",function(e){if(e.target.closest("a"))return;h.classList.toggle("closed")});
    });
  }
  // 3 规则 ID：设锚点，悬停显示「#」，点击复制链接
  function ids(){
    art.querySelectorAll("[data-id]").forEach(function(el){
      var id=el.dataset.id; el.id=id;
      var a=document.createElement("a");a.className="idlink";a.textContent="#"+id;a.href="#"+id;a.title="复制链接";
      a.addEventListener("click",function(e){e.preventDefault();var u=location.href.split("#")[0]+"#"+id;history.replaceState(null,"","#"+id);
        (navigator.clipboard?navigator.clipboard.writeText(u):Promise.reject()).then(function(){toast("已复制 "+id)},function(){toast("链接："+u)});});
      var tgt=el.tagName==="TR"?el.cells[0]:el; tgt.appendChild(a);
    });
  }
  function toast(t){var d=document.getElementById("toast");if(!d){d=document.createElement("div");d.id="toast";document.body.appendChild(d);}d.textContent=t;d.style.display="block";clearTimeout(d._t);d._t=setTimeout(function(){d.style.display="none"},1600);}
  // 4 本页目录：只列当前可见的 h2/h3，滚动时高亮
  var nav;
  function toc(){
    if(!nav){nav=document.createElement("nav");nav.id="toc";var h1=art.querySelector("h1");(h1&&h1.parentNode===art?h1:art.firstChild).after(nav);}
    nav.innerHTML='<div class="t">本页目录</div>';
    nav.querySelector(".t").addEventListener("click",function(){nav.classList.toggle("open")});
    var k=0;
    art.querySelectorAll("h2,h3").forEach(function(h){
      if(!h.offsetParent)return; if(!h.id)h.id="s"+(++k)+"-"+h.textContent.trim().slice(0,12);
      var a=document.createElement("a");a.href="#"+h.id;a.textContent=h.textContent.trim();if(h.tagName==="H3")a.className="l3";
      a.addEventListener("click",function(){var p=h;while(p){if(p.classList&&p.classList.contains("fold-b")&&p.previousElementSibling)p.previousElementSibling.classList.remove("closed");p=p.parentElement;}h.classList.remove("closed");});
      nav.appendChild(a);
    });
  }
  function spy(){
    if(!nav)return; var best=null;
    nav.querySelectorAll("a").forEach(function(a){var h=document.getElementById(a.getAttribute("href").slice(1));if(h&&h.getBoundingClientRect().top<120)best=a;});
    nav.querySelectorAll("a").forEach(function(a){a.classList.toggle("on",a===best)});
  }
  fold("h3",["H2","H3"]); fold("h2",["H2"]); ids();
  bind(".tabs",".tab"); bind(".subtabs",".subtab"); toc();
  var tb=document.querySelector(".tabs"); if(tb)document.documentElement.style.setProperty("--sticky-top",tb.offsetHeight+"px");
  window.addEventListener("scroll",spy,{passive:true});
})();
