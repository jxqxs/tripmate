// 设计坐标系 1080 × 1350。照片槽位按绘制顺序排列，后画的最靠上。
// [左, 上, 宽, 高, 旋转角度, 白边, 底部留白]。旋转中心在照片中心。
(function (ns) {
  'use strict';
  const layouts = [
    ['collage','旅行拼贴','草木方格纸，两张照片斜叠','herb',[[84,320,889,539,-3.4,22,24],[661,684,340,354,7.7,20,95]]],
    ['magazine','独立杂志','横幅主图与右下特写','linen',[[0,229,1080,549],[668,890,356,390]]],
    ['ticket','纪念票根','齿孔、双格底片与日期存根','post',[[120,425,493,335],[625,425,331,335]]],
    ['postcard','远方明信片','风景正片配寄语和邮戳','tide',[[60,60,960,711]]],
    ['portrait','侧栏长卷','纵幅照片与竖排标题','sakura',[[60,64,647,902]]],
    ['letter','一页来信','小幅照片与横线信纸','coffee',[[204,221,674,436,2.6,22,77]]],
    ['film','三格胶片','竖向电影底片与旁白','night',[[106,119,493,334],[106,507,493,334],[106,895,493,334]]],
    ['route','沿途三站','顺序标记串联三处片段','hike',[[110,231,455,295,-4,16,18],[551,462,412,292,5,16,18],[97,709,404,267,-2,16,18]]],
    ['polaroid','拍立得墙','两小一大，交错留白','sakura',[[98,105,423,396,-7,20,66],[572,130,399,387,6,20,66],[136,665,395,465,4,19,78]]],
    ['contact','四格收藏','等宽照片矩阵与底部摘记','night',[[60,229,469,371],[550,229,470,371],[60,621,469,371],[550,621,470,371]]]
  ].map(([id,name,description,defaultPack,rects])=>({
    id,name,description,defaultPack,
    slots:rects.map(([x,y,w,h,angle=0,border=0,foot=border])=>({x,y,w,h,angle,border,foot}))
  }));

  // 每套素材有独立的纸张纹理、两种胶带、贴纸、印章与撕纸。
  const packs = [
    ['herb','草木标本','压叶 · 方格纸','GARDEN','f9f3e2 e6ead7 253b34 24574e 758455 b7c29a b04c30 e6b659 ccb083'],
    ['post','复古航邮','航空贴 · 红蓝斜纹','AIR MAIL','f8f1df e2e8ec 243547 2e5375 587b97 aabdc9 b7362b de8572 becbd3'],
    ['linen','素色纸笺','折角便签 · 亚麻纹','NOTES','f8f5ee eae3d8 372f29 5b493c a7947b d8ccba 8c5c48 d9bda2 c5ab85'],
    ['sakura','春日花信','樱花枝 · 粉色波点','BLOSSOM','fff3f1 f4e3e1 51303d 8c3d53 b7627c f0b7bc 9f3644 ebac99 e5c0bd'],
    ['tide','海岸来风','帆船 · 海浪纹','AT SEA','f2f6f0 dcedec 193a4d 105779 338c9e a1d5d3 bd4a34 f3b671 93c6c8'],
    ['hike','山野漫游','山峰徽章 · 等高线','OUTDOORS','f4efdd ebe4c9 2d3e35 314b3d 557456 bbbe89 a34224 e4a54f c5b789'],
    ['coffee','咖啡小店','手绘拿铁 · 桌布格','CAFE','fbf0df eddcc5 482d26 713923 90563c dfb98e 974a35 e1a570 d4b08d'],
    ['night','夜航星图','弯月与星群 · 星轨','MOON','f3f1fa e0e2ee 242941 283257 525e88 b8bade 884664 d2a558 adafd2']
  ].map(([id,name,description,stamp,hex])=>{
    const [paper,light,ink,deep,leaf,pale,rust,accent,kraft]=hex.split(' ').map(v=>'#'+v);
    return {id,name,description,stamp,paper,light,ink,deep,leaf,pale,rust,accent,kraft};
  });

  const clamp=(x,min=0,max=1)=>Math.max(min,Math.min(max,x));
  const getLayout=id=>layouts.find(v=>v.id===id);
  const getPack=id=>packs.find(v=>v.id===id);
  function normalizeCrop(c={}){
    const n=(v,d)=>Number.isFinite(v)?v:d;
    return {x:clamp(n(c.x,.5)), y:clamp(n(c.y,.5)), zoom:clamp(n(c.zoom,1),1,3)};
  }
  // x / y 表示在可裁切的溢出量里 平移 0%–100%，不是原图的绝对像素位置。
  function cropBox(iw,ih,slot,crop){
    if(!(iw>0&&ih>0)) throw new Error('照片尚未解码');
    const c=normalizeCrop(crop), k=Math.max(slot.w/iw,slot.h/ih)*c.zoom;
    const w=Math.min(iw,slot.w/k), h=Math.min(ih,slot.h/k);
    return {x:(iw-w)*c.x, y:(ih-h)*c.y, w,h, dx:Math.max(0,iw*k-slot.w),dy:Math.max(0,ih*k-slot.h)};
  }
  // 推荐只用照片比例与字数，不上传图像。recent 里放最近用过的版式 ID。
  function recommend(photos,note='',recent=[]){
    const n=photos.length;
    if(n<1||n>4) throw new RangeError('每页选 1–4 张照片。更多照片请分页。');
    const score=l=>{
      let s=l.slots.reduce((sum,slot,i)=>{
        const im=photos[i], ratio=(im.naturalWidth||im.width)/(im.naturalHeight||im.height);
        return sum+Math.abs(Math.log((slot.w/slot.h)/ratio));
      },0);
      if(recent.includes(l.id)) s+=1.2;
      if(l.id==='letter' && Array.from(note).length>=42) s-=.63;
      if(l.id==='portrait' && (photos[0].naturalWidth||photos[0].width)<(photos[0].naturalHeight||photos[0].height)) s-=.28;
      return s;
    };
    return layouts.filter(l=>l.slots.length===n).sort((a,b)=>score(a)-score(b))[0].id;
  }
  Object.assign(ns,{layouts,packs,getLayout,getPack,normalizeCrop,cropBox,recommend,clamp,
    width:1080,height:1350,limits:{title:12,place:12,note:60}});
})(globalThis.TripJournal ||= {});
