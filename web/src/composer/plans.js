// 所有矩形使用同一张逻辑纸的坐标，单位相同。局部模块不会再创建页面、标题或背景。
// 每行 [块 ID, 局部样式, 左, 上, 宽, 高, 绕中心的角度]。先画靠下的层。
(function (C) {
  'use strict';
  const kinds = {
    head: ['页标题', ['script','press','index']],
    hero: ['主照片', ['collage','postcard','magazine','portrait','polaroid']],
    near: ['第二组照片', ['polaroid','stack','collage','contact','film','postcard','magazine','portrait']],
    roll: ['第三组照片', ['film','stack','contact','polaroid','collage','postcard','magazine']],
    first: ['随笔一', ['pencil','letter','column','memo']],
    last: ['随笔二', ['pencil','letter','column','memo']],
    pass: ['纪念票', ['ticket','cafe','stub']],
    path: ['足迹', ['route','dots','list']],
    decor: ['页边装饰', ['sticker','stamp','tape','accent','stars','ink']]
  };
  const styles = {
    script:'手写页首',press:'杂志页首',index:'索引页首',collage:'斜角拼贴',postcard:'明信片',
    magazine:'杂志裁切',portrait:'宽白边',polaroid:'拍立得',stack:'错叠小相片',contact:'相纸矩阵',film:'胶片',
    pencil:'随手记',letter:'撕页信纸',column:'分栏摘记',memo:'彩色便签',
    ticket:'齿孔票根',cafe:'店铺小票',stub:'印色存根',route:'手绘路线',dots:'车站线',list:'行程索引',
    sticker:'主题贴纸',stamp:'圆邮戳',tape:'主胶带',accent:'副胶带',stars:'手绘星标',ink:'花枝线描'
  };
  const specs = [
    ['walk','散步拾遗','错落拼贴、珍藏票根和横向胶片','herb',[
      ['head','script',65,36,959,140,-1.6],
      ['hero','collage',58,220,648,441,-3.8],
      ['first','pencil',730,199,301,294,1],
      ['pass','ticket',111,639,478,151,-4.5],
      ['near','polaroid',626,508,381,425,6.5],
      ['last','letter',55,816,540,229,.5],
      ['roll','film',53,1108,742,259,1.7],
      ['path','route',826,985,206,369,0],
      ['d1','sticker',632,909,274,161,-19],
      ['d2','stars',38,175,88,57,7]
    ]],
    ['transit','途中存根','长幅主图、交叠拍立得和票夹','post',[
      ['head','index',51,38,978,110,0],
      ['hero','portrait',544,187,470,652,1.5],
      ['pass','stub',55,170,520,164,-3.5],
      ['first','column',69,373,431,253,-1],
      ['near','polaroid',100,662,409,381,-6.5],
      ['last','pencil',554,888,458,216,1],
      ['path','dots',67,1069,436,81,0],
      ['roll','contact',55,1180,975,196,0],
      ['d1','stamp',855,730,148,148,12],
      ['d2','sticker',426,671,207,128,-16]
    ]],
    ['negative','时光底片','竖向底片与侧栏手记','night',[
      ['head','press',53,34,975,113,0],
      ['roll','film',59,186,343,952,-1.7],
      ['hero','magazine',438,189,586,382,0],
      ['first','column',441,600,573,202,0],
      ['path','list',438,846,153,249,0],
      ['near','collage',624,845,374,287,6],
      ['last','letter',561,1176,463,203,-1.5],
      ['pass','ticket',53,1200,468,155,-4],
      ['d1','sticker',293,1053,223,134,-7]
    ]],
    ['mail','湖畔来信','明信片、便签与相册内页','tide',[
      ['head','script',74,49,932,123,1.1],
      ['hero','postcard',57,220,580,432,-3.1],
      ['first','letter',675,208,343,349,2],
      ['path','route',70,700,478,142,.8],
      ['last','pencil',68,874,507,197,-1],
      ['roll','polaroid',69,1122,523,249,-2.3],
      ['near','portrait',637,744,352,480,3.3],
      ['pass','cafe',572,572,435,153,5],
      ['d1','stamp',889,1185,149,145,-9],
      ['d2','sticker',615,1227,260,157,-9]
    ]],
    ['folio','风景特刊','通栏封面、手写摘记与小幅照片','linen',[
      ['hero','magazine',0,0,1080,478,0],
      ['head','press',62,482,959,118,0],
      ['first','column',66,640,448,223,0],
      ['roll','contact',553,644,463,367,0],
      ['near','collage',72,904,425,352,-3.4],
      ['last','column',560,1047,452,203,0],
      ['pass','stub',80,1250,424,140,2],
      ['path','dots',551,1281,467,104,0],
      ['d1','sticker',810,399,228,137,-7]
    ]],
    ['archive','标本夹页','两幅错位相片、手绘路线与角落小集','coffee',[
      ['head','index',54,37,971,112,0],
      ['hero','polaroid',60,207,414,547,-4],
      ['near','postcard',517,208,482,351,3.5],
      ['first','pencil',524,597,475,194,0],
      ['pass','cafe',61,811,488,158,-4],
      ['path','route',597,812,413,162,2],
      ['roll','stack',547,1031,448,323,3],
      ['last','memo',70,1026,425,293,-2],
      ['d1','sticker',380,690,167,104,-8],
      ['d2','stars',917,146,104,66,15]
    ]]
  ];
  // 一个片段可以跨过几个图层。它没有额外的矩形背景，组内的每个模块仍可单独编辑。
  const fragments={
    walk:[['登高纪念','hero','first','pass','d2'],['花间随笔','near','last','d1'],['沿途底片','roll','path']],
    transit:[['车票与摘记','pass','first'],['风景与邮戳','hero','d1'],['随身照片','near','d2','path'],['尾声','last','roll']],
    negative:[['长条底片','roll','d1','pass'],['风景摘记','hero','first'],['路边小景','near','path','last']],
    mail:[['风景与足迹','hero','path'],['信纸与票根','first','pass'],['照片与邮戳','near','d1','d2'],['附记','last','roll']],
    folio:[['通栏风景','hero','d1'],['贴票随笔','first','near','pass'],['照片与行程','roll','last','path']],
    archive:[['首页收藏','hero','d1','pass'],['路线摘记','near','d2','first','path'],['小相片与便签','roll','last']]
  };
  const plans=specs.map(([id,name,summary,defaultPack,rows])=>({
    id,name,summary,defaultPack,fragments:fragments[id].map(([label,...ids])=>({label,ids})),
    blocks:rows.map(([key,style,x,y,w,h,a])=>({
      id:key,kind:kinds[key]?key:'decor',style,x,y,w,h,a
    }))
  }));
  function blank(planId='walk',packId){
    const plan=plans.find(p=>p.id===planId);
    if(!plan)throw new Error('找不到整页排版');
    return {
      version:2,plan:planId,pack:packId||plan.defaultPack,
      title:'',place:'',date:'',first:'',last:'',label1:'',label2:'',
      stops:['','',''],blocks:plan.blocks.map(b=>({...b})),photos:[],split:0
    };
  }
  // 三组照片独立分配。主图占 1，第二、第三组各自最多容纳 3、4 张。
  function partition(count,split=0){
    if(!Number.isInteger(count)||count<1||count>8)throw new RangeError('一页可放 1 到 8 张照片');
    const near=count===1?0:Math.max(1,count-5,Math.min(count===2?1:count-2,3,split||Math.floor((count-1)/2)));
    const indices=Array.from({length:count},(_,i)=>i);
    return {hero:[0],near:indices.slice(1,1+near),roll:indices.slice(1+near)};
  }
  function changePlan(page,id){
    const fresh=blank(id,page.pack);
    return {...page,plan:id,blocks:fresh.blocks};
  }
  function sectionOf(page,id){
    const p=plans.find(p=>p.id===page.plan);
    const s=p.fragments.find(section=>section.ids.includes(id));
    if(!s)return {label:id==='head'?'页首':'单独装饰',ids:[id]};
    return {label:s.label,ids:s.ids.filter(i=>page.blocks.some(b=>b.id===i))};
  }
  function shift(page,id,dx,dy,whole=false){
    const ids=whole?sectionOf(page,id).ids:[id];
    const group=page.blocks.filter(b=>ids.includes(b.id));
    if(!group.length||![dx,dy].every(Number.isFinite))throw Error('请检查移动对象与距离');
    const clamp=(d,a,b)=>Math.min(Math.max(b,0),Math.max(Math.min(a,0),d));
    const x=clamp(Math.round(dx),-Math.min(...group.map(b=>b.x)),1080-Math.max(...group.map(b=>b.x+b.w)));
    const y=clamp(Math.round(dy),-Math.min(...group.map(b=>b.y)),1440-Math.max(...group.map(b=>b.y+b.h)));
    return {...page,blocks:page.blocks.map(b=>ids.includes(b.id)?{...b,x:b.x+x,y:b.y+y}:b)};
  }
  function regroup(page,id){
    // 只换局部表现手法。保持文字、照片、素材包、坐标和角度。
    const ids=id?sectionOf(page,id).ids:null;
    const blocks=page.blocks.map(b=>{
      if(['head','decor'].includes(b.kind)||(ids&&!ids.includes(b.id)))return {...b};
      const styles=kinds[b.kind][1];
      return {...b,style:styles[(styles.indexOf(b.style)+1)%styles.length]};
    });
    return {...page,blocks};
  }
  const limits={title:12,place:12,label1:8,label2:8,first:48,last:48};
  function validate(page){
    if(!page||page.version!==2||!plans.some(p=>p.id===page.plan)||!globalThis.TripJournal.getPack(page.pack))throw new Error('未知手账版本、排版或素材包');
    if(!Array.isArray(page.photos)||!Number.isInteger(page.split)||page.split<0||page.split>3)throw new Error('照片分组不正确');
    partition(page.photos.length,page.split);
    if(page.photos.some(p=>!p||typeof p.id!=='string'||!p.id)||new Set(page.photos.map(p=>p.id)).size!==page.photos.length)throw new Error('请为每一格指定唯一的照片实例 ID');
    if(page.photos.some(p=>p.crop!==undefined&&(!p.crop||!['x','y','zoom'].every(k=>p.crop[k]===undefined||Number.isFinite(p.crop[k])))))throw new Error('请检查照片取景参数');
    for(const [k,n] of Object.entries(limits)){
      if(typeof page[k]!=='string'||Array.from(page[k]).length>n)throw new Error(k+' 最多 '+n+' 字');
    }
    if(!Array.isArray(page.stops)||page.stops.length!==3||page.stops.some(s=>typeof s!=='string'||Array.from(s).length>6))throw new Error('三处足迹各不超过 6 字');
    if(typeof page.date!=='string'||(page.date&&(!/^\d{4}-\d{2}-\d{2}$/.test(page.date)||!Number.isFinite(Date.parse(page.date))||new Date(page.date).toISOString().slice(0,10)!==page.date)))throw new Error('请检查行程日期');
    if(!Array.isArray(page.blocks)||page.blocks.length>20)throw new Error('整页最多 20 块');
    const ids=new Set();
    for(const b of page.blocks){
      if(!b||typeof b.id!=='string'||!b.id||ids.has(b.id)||!Object.hasOwn(kinds,b.kind)||!kinds[b.kind][1].includes(b.style))throw new Error('局部样式不匹配');
      if(b.kind!=='decor'&&b.kind!==b.id)throw new Error('页面块 ID 不一致');
      if(b.hidden!==undefined&&(typeof b.hidden!=='boolean'||['head','hero','near','roll'].includes(b.kind)))throw new Error('请检查模块的显示状态');
      if(![b.x,b.y,b.w,b.h,b.a].every(Number.isFinite)||b.w<30||b.h<20||b.w>1600||b.h>1600||Math.abs(b.a)>60||b.x>1080||b.y>1440||b.x+b.w<0||b.y+b.h<0)throw new Error('模块超出页面范围');
      const min={head:[760,105],hero:[140,120],near:[140,120],roll:[140,120],first:[200,120],last:[200,120],path:[105,62],pass:[360,110],decor:[30,20]}[b.kind];
      if(b.w<min[0]||b.h<min[1])throw new Error('请放大“'+kinds[b.kind][0]+'”');
      ids.add(b.id);
    }
    for(const key of Object.keys(kinds))if(key!=='decor'&&!page.blocks.some(b=>b.kind===key))throw new Error('缺少 '+key+' 模块');
    return true;
  }
  Object.assign(C,{plans,styles,kinds,limits,blank,partition,changePlan,sectionOf,shift,regroup,validate,width:1080,height:1440});
})(globalThis.TripComposer ||= {});
