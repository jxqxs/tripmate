// 整页只创建一个 Canvas。每个内容块在自己的局部坐标里直接绘制。
// 传入的 images 已解码，顺序与 page.photos 一致。这里没有网络与模型调用。
(function(C,J){
  'use strict';
  const radians=angle=>angle*Math.PI/180;
  const photoKinds=['hero','near','roll'];
  function local(b,x,y){
    const dx=x-b.x-b.w/2,dy=y-b.y-b.h/2,a=radians(b.a);
    return {x:dx*Math.cos(a)+dy*Math.sin(a)+b.w/2,y:dy*Math.cos(a)-dx*Math.sin(a)+b.h/2};
  }
  function world(b,x,y){
    const dx=x-b.w/2,dy=y-b.h/2,a=radians(b.a);
    return {x:dx*Math.cos(a)-dy*Math.sin(a)+b.x+b.w/2,y:dx*Math.sin(a)+dy*Math.cos(a)+b.y+b.h/2};
  }
  function inside(b,x,y){
    const pt=local(b,x,y);
    return pt.x>=0&&pt.y>=0&&pt.x<b.w&&pt.y<b.h;
  }
  function pick(result,x,y,photosOnly=false){
    for(const b of [...result.blocks].reverse()){
      const slot=[...result.slots].reverse().find(s=>s.block===b.id&&inside(s,x,y));
      if(slot)return {id:b.id,index:slot.index,slot};
      if(!photosOnly&&inside(b,x,y))return {id:b.id,index:-1};
    }
    return null;
  }
  function flow(ctx,raw,width){
    const rows=[];
    for(const para of raw.split(/\r?\n/)){
      let row='';
      for(const ch of Array.from(para.trim())){
        if(ctx.measureText(row+ch).width<=width||!row)row+=ch;
        else if('。！、，：；？！）》」….,!?”'.includes(ch)){rows.push(row+ch);row=''}
        else{rows.push(row);row=ch}
      }
      if(row)rows.push(row);
    }
    return rows;
  }

  function draw(canvas,page,images,{scale=1,assets={},selection=null,print=false}={}){
    if(page.version!==3)C.validate(page);
    if(!Number.isFinite(scale)||scale<.1||scale>3)throw new Error('画布缩放应为 0.1–3');
    if(images.length!==page.photos.length)throw new Error('照片和页面中的照片 ID 数量不同');
    for(const photo of images)if(!(photo?.naturalWidth??photo?.width)&&!(photo==null&&page.version===3))throw new Error('有照片尚未加载完成');
    const w=Math.round(C.width*scale),h=Math.round(C.height*scale);
    if(canvas.width!==w)canvas.width=w;
    if(canvas.height!==h)canvas.height=h;
    const ctx=canvas.getContext('2d'),p=J.getPack(page.pack);
    const result={blocks:page.blocks.filter(b=>!b.hidden).map(b=>({...b})),slots:[],paragraphs:[],warnings:[]};
    const groups=page.groups||C.partition(images.length,page.split);
    const date=page.date.replaceAll('-','.'),md=date?date.slice(5):'旅 行';
    const cream='#fffdf4';
    ctx.save();
    ctx.setTransform(w/C.width,0,0,h/C.height,0,0);
    ctx.imageSmoothingQuality='high';
    const base=J.paint(ctx,p,357+page.plan.length,scale,assets);
    const {box,line,dot,around,text,typeFit,paper,texture,shade,hand,kaiti,song,sans,mono}=base;
    let {rip,tape,sticker,stamped}=base;
    const max2=(str,x,y,sz,width,font,color,weight=400,align='left')=>
      typeFit(str,x,y,sz,width,font,color,weight,align);
    function brush(x,y,width,color){
      around(x,y,-1,()=>{
        ctx.lineCap='round';ctx.strokeStyle=color;ctx.lineWidth=15;
        ctx.beginPath();ctx.moveTo(3,0);ctx.bezierCurveTo(width*.32,-8,width*.75,3,width,0);ctx.stroke();
      });
    }
    function spark(x,y,r,c){
      ctx.beginPath();
      for(let i=0;i<8;i++){
        const a=i*Math.PI/4,d=i%2?r*.27:r;
        ctx.lineTo(x+d*Math.cos(a),y+d*Math.sin(a));
      }
      ctx.closePath();ctx.fillStyle=c;ctx.fill();
    }
    // 钢笔线条插画，也作为减少照片时的空位装饰。
    function ink(x,y,w,h,angle){
      around(x,y,angle,()=>{
        const k=Math.min(w/278,h/172);ctx.scale(k,k);
        ctx.lineWidth=2.8;ctx.strokeStyle=p.deep;ctx.lineCap='round';
        const stem=t=>({x:-122+212*t,y:38-85*t+15*Math.sin(t*Math.PI)});
        ctx.beginPath();
        for(let i=0;i<=40;i++){const pt=stem(i/40);ctx.lineTo(pt.x,pt.y)}
        ctx.stroke();
        function leaf(t,a,len){
          const q=stem(t);
          around(q.x,q.y,a,()=>{
            ctx.scale(len/54,len/54);
            ctx.lineWidth=2.2;ctx.beginPath();ctx.moveTo(0,0);
            ctx.bezierCurveTo(14,-15,34,-9,54,-1);
            ctx.bezierCurveTo(39,3,19,18,0,0);ctx.closePath();
            ctx.fillStyle=p.pale+'55';ctx.fill();ctx.stroke();
            line(0,0,44,-1,p.deep,1.2);
            for(let j=0;j<3;j++)line(12+7*j,0,19+7*j,-4.8,p.deep,.85);
          });
        }
        [[.14,-77,50],[.22,32,49],[.32,-66,56],[.43,27,62],[.53,-76,49],[.62,14,54],[.73,-71,43],[.80,10,49],[.98,-25,41]]
          .forEach(args=>leaf(...args));
        const q=stem(.87);
        for(const [dx,dy] of [[-3,-25],[8,-21],[19,-14]]){
          line(q.x,q.y,q.x+dx,q.y+dy,p.deep,1.6);dot(q.x+dx,q.y+dy,4.7,p.rust);
        }
      });
    }
    function background(){
      ctx.save();ctx.scale(1,1440/1350);paper(!['folio','negative'].includes(page.plan));ctx.restore();
      if(page.plan==='solo'){
        rip(-32,1007,457,506,p.kraft,4);rip(707,1331,536,181,p.pale,-4);
        tape(122,13,371,39,-3,1);
      }else if(page.plan==='trio'){
        rip(-110,72,453,492,p.kraft,-4);rip(846,582,318,375,p.pale,8);
        rip(-70,1139,494,423,p.kraft,4);tape(930,24,359,38,6,1);
      }else if(page.plan==='walk'){
        rip(-95,-49,308,85,p.kraft,-4);rip(750,443,447,476,p.kraft,6);
        rip(-39,1240,540,280,p.kraft,4);rip(584,1394,573,196,p.leaf,-2);
      }else if(page.plan==='transit'){
        rip(695,-62,433,102,p.kraft,-4);rip(-117,783,495,219,p.kraft,3.5);
        tape(1064,538,833,25,90);
      }else if(page.plan==='negative'){
        box(0,0,17,1440,p.deep);box(1070,0,10,1440,p.deep);
        rip(-54,1103,463,428,p.kraft,-7);
      }else if(page.plan==='mail'){
        rip(-75,-55,826,136,p.kraft,-5);rip(764,702,520,514,p.kraft,3);
        tape(536,1421,1094,28,0);
      }else if(page.plan==='folio'){
        box(0,450,1080,150,p.paper);line(60,615,1021,615,p.ink,1.8);
        rip(-42,1181,547,391,p.kraft,5);
      }else{
        rip(-130,135,354,716,p.kraft,-8);rip(640,1173,621,316,p.kraft,-6);
        tape(172,16,398,28,2,1);
      }
    }
    function heading(b){
      const {w,h,style}=b;
      if(style==='script'){
        const section=page.place;
        max2(section,2,31,28,314,sans,p.deep,500);
        const x=section?Math.min(314,ctx.measureText(section).width)+35:0;
        if(section&&date)line(x-8,21,x+56,21,p.deep,2);
        text(date,section?x+78:0,30,26,mono,p.deep,'left',400,213);
        const size=Math.min(85,h*.65,(w-222)/Math.max(1,Array.from(page.title).length));
        const ww=Math.min(w-222,size*Array.from(page.title).length);
        if(page.title)brush(2,h-5,ww,p.accent+'b8');
        max2(page.title,-2,h-6,size,w-222,kaiti,p.ink,700);
        stamped(w-88,h*.54,84,12,md,p.stamp,p.rust,true);
      }else if(style==='press'){
        text('FIELD   NOTES',0,22,23,mono,p.deep,'left',700);
        line(221,12,w-315,12,p.deep,2);
        max2(page.title,-3,h-3,76,w-322,song,p.ink,700);
        max2(page.place,w,h*.48,34,280,song,p.ink,500,'right');
        text(date,w,h-5,26,mono,p.deep,'right',400,280);
      }else{
        box(0,4,8,h-11,p.rust);
        max2(page.title,30,h*.73,75,w-343,kaiti,p.ink,700);
        max2(page.place,w,h*.38,32,283,sans,p.ink,500,'right');
        text(date,w,h*.84,26,mono,p.rust,'right',700,276);
        line(0,h+8,w,h+8,p.ink,2.2);
      }
    }
    function paragraph(b){
      const {w,h,style}=b,primary=b.kind==='first';
      const raw=(b.section?.body??(primary?page.first:page.last)).trim();
      const label=(b.section?.heading??(primary?page.label1:page.label2)).trim();
      if(!raw&&!label){ink(w/2,h/2,w*.8,h*.66,-12);return}
      const paperNote=style==='letter'||style==='memo';
      const margin=paperNote?20:4;
      const left=margin+(style==='column'?15:0),avail=w-left-margin-3;
      if(style==='letter')rip(0,0,w,h,'#fffdf5',0);
      if(style==='memo'){
        ctx.save();shade(8,5);box(0,0,w,h,p.light);ctx.restore();
        tape(w*.74,1,Math.min(144,w*.36),37,4,1);
      }
      if(style==='column')box(0,6,4,h-12,p.rust);
      let y=paperNote?18:4;
      if(label){
        const font=style==='column'?song:kaiti;
        const size=Math.min(36,avail/Math.max(1,Array.from(label).length));
        if(style==='pencil'||style==='memo')brush(left+5,y+size-2,Math.min(avail-15,size*Array.from(label).length),p.accent+'a8');
        max2(label,left,y+size-2,size,avail,font,p.deep,700);
        y+=size+14;
      }
      if(!raw)return;
      const maxY=h-(paperNote?16:6),font=style==='column'?song:kaiti;
      const limit=Math.min(page.plan==='solo'?41:34,Math.floor(w/11)+3);
      let lines,step,s;
      for(s=limit;s>=16;s--){
        ctx.font='400 '+s+'px '+font;
        lines=flow(ctx,s<24?raw.replace(/\s*\n+\s*/g,' '):raw,avail);
        step=Math.min(s*1.53,(maxY-y-s)/Math.max(1,lines.length-1));
        if(lines.length===1||step>=s*1.22)break;
      }
      if(s<16)throw new Error('这块文字排不下，请放大内容块或缩短随笔');
      if(s<21)result.warnings.push('随笔字号较小，建议放大内容块');
      for(const [i,row] of lines.entries()){
        const base=y+s*.87+i*step;
        if(style==='letter'||style==='pencil')line(left,base+7,w-margin,base+7,p.deep+'3d',1.3);
        text(row,left,base,s,font,p.ink,'left',400,avail);
      }
      result.paragraphs.push({id:b.id,size:s,lines});
    }
    function photo(b,i,x,y,w,h){
      const im=images[i],slot=page.photos[i],crop=im?J.cropBox(im.naturalWidth??im.width,im.naturalHeight??im.height,{w,h},slot.crop):{dx:0,dy:0};
      if(im)ctx.drawImage(im,crop.x,crop.y,crop.w,crop.h,x,y,w,h);
      else {
        ctx.save();ctx.translate(x,y);
        C.illustrate(ctx,p,w,h,slot.motif,print?'':slot.hint);
        ctx.restore();
      }
      if(page.version===3&&!slot.hint)return;
      const center=world(b,x+w/2,y+h/2);
      result.slots.push({block:b.id,index:i,x:center.x-w/2,y:center.y-h/2,w,h,a:b.a,crop});
    }
    function photoSet(b){
      const {w,h,style}=b,indices=groups[b.kind],n=indices.length;
      if(page.version===3&&n===1&&!page.photos[indices[0]].hint){
        // A section with no photo hint gets a keepsake, never a disabled upload box.
        if(page.photos[indices[0]].motif==='book'){
          around(w*.5,h*.5,-11,()=>{
            const sw=Math.min(w*.88,h*1.55),sh=sw*.51;
            ctx.save();shade(10,6);box(-sw/2,-sh/2,sw,sh,'#fff6dc');ctx.restore();
            ctx.strokeStyle=p.deep;ctx.lineWidth=2;ctx.strokeRect(-sw*.47,-sh*.44,sw*.94,sh*.88);
            line(sw*.22,-sh*.42,sw*.22,sh*.42,p.deep,2,[4,6]);
            text('BOOKMARK',-sw*.13,-sh*.11,sw*.081,mono,p.deep,'center',700,sw*.59);
            text('one more page',-sw*.13,sh*.24,sw*.105,hand,p.rust,'center',400,sw*.58);
            stamped(sw*.35,0,sw*.097,18,md,p.stamp,p.rust);
            tape(-sw*.21,-sh*.48,sw*.44,sh*.22,4,1);
          });
        }else{
          ink(w*.47,h*.48,w*.87,h*.71,-12);
          stamped(w*.76,h*.71,Math.min(w,h)*.17,12,md,p.stamp,p.rust);
        }
        return;
      }
      if(!n){
        if(b.kind==='near'){
          ink(w/2,h*.43,w*.85,h*.59,-15);
          max2('a little pause',w/2,h*.83,53,w*.87,hand,p.deep,400,'center');
        }else{
          const vertical=h>w;
          if(vertical){
            sticker(w*.5,h*.23,w*.93,-16);
            stamped(w*.5,h*.52,Math.min(w*.36,h*.14),14,md,p.stamp,p.rust);
            ink(w*.5,h*.82,w*.90,h*.28,25);
          }else{
            ink(w*.34,h*.48,w*.55,h*.79,-7);stamped(w*.78,h*.5,Math.min(w*.18,h*.4),14,md,p.stamp,p.rust,true);
          }
        }
        return;
      }
      const border=Math.max(8,Math.min(19,Math.min(w,h)*.045));
      const shadeBox=(fill)=>{ctx.save();shade(17,8);box(0,0,w,h,fill);ctx.restore()};
      if(style==='stack'){
        // 子相片有自己的转角，取景和命中检测用父、子变换组合后的坐标。
        const cols=h>w*1.55?1:w>h*1.75?n:Math.min(2,n);
        const rows=Math.ceil(n/cols),cw=w/cols,rh=h/rows;
        for(let j=0;j<n;j++){
          const row=Math.floor(j/cols),col=j%cols;
          const count=Math.min(n-row*cols,cols);
          const cx=(col+.5+(cols-count)*.5)*cw;
          const cy=(row+.5)*rh+(cols>1?(col%2?.047:-.047)*rh:0);
          const rw=cw*(cols>1?1.026:.91),hh=rh*(rows>1?1.01:.86);
          const turn=[-6,4,3,-4][j],pad=Math.min(14,rw*.055,hh*.07);
          const center=world(b,cx,cy);
          const child={id:b.id,x:center.x-rw/2,y:center.y-hh/2,w:rw,h:hh,a:b.a+turn};
          around(cx,cy,turn,()=>{
            ctx.translate(-rw/2,-hh/2);
            ctx.save();shade(13,6);box(0,0,rw,hh,cream);ctx.restore();
            photo(child,indices[j],pad,pad,rw-2*pad,hh-2.45*pad);
            if(j===0||j===n-1)tape(rw*.53,pad*.6,Math.min(rw*.55,146),Math.min(hh*.15,36),j?-7:6,j?1:0);
          });
        }
        return;
      }
      if(style==='film'){
        const vertical=h>w*1.15, rail=Math.min(35,Math.min(w,h)*.09);
        shadeBox('#222422');
        const lead=vertical?h:w,lateral=vertical?w:h;
        const holes=Math.max(6,Math.floor(lead/34)),step=lead/holes;
        for(let k=0;k<holes;k++){
          const t=(k+.5)*step;
          for(const s of [rail*.5,lateral-rail*.5]){
            if(vertical)box(s-rail*.25,t-step*.20,rail*.5,step*.4,p.paper);
            else box(t-step*.20,s-rail*.25,step*.4,rail*.5,p.paper);
          }
        }
        const gap=10,span=(lead-gap*(n+1))/n;
        for(let j=0;j<n;j++){
          const z=gap+(span+gap)*j;
          if(vertical)photo(b,indices[j],rail,z,w-2*rail,span);
          else photo(b,indices[j],z,rail,span,h-2*rail);
        }
        return;
      }
      let pad=border,foot=pad;
      if(style==='magazine'){pad=foot=0}
      else if(style==='postcard'){
        shadeBox(cream);
        const len=Math.min(17,w/20,h/11);
        for(let a=len/2;a<w;a+=len){dot(a,0,len*.33,p.paper);dot(a,h,len*.33,p.paper)}
        for(let a=len/2;a<h;a+=len){dot(0,a,len*.33,p.paper);dot(w,a,len*.33,p.paper)}
        pad=foot=Math.min(len*1.45,25);
      }else{
        shadeBox(style==='contact'?p.ink:cream);
        if(style==='polaroid')foot=Math.min(83,h*.18);
        if(style==='portrait')pad=foot=Math.min(34,Math.min(w,h)*.072);
        if(style==='contact')pad=foot=9;
      }
      const iw=w-2*pad,ih=h-pad-foot;
      const gap=style==='contact'?8:10;
      const put=(j,x,y,rw,rh)=>photo(b,indices[j],x+pad,y+pad,rw,rh);
      if(n===1)put(0,0,0,iw,ih);
      else if(n===2){
        if(iw>ih*.95){
          const a=(iw-gap)/2;put(0,0,0,a,ih);put(1,a+gap,0,a,ih);
        }else{
          const a=(ih-gap)/2;put(0,0,0,iw,a);put(1,0,a+gap,iw,a);
        }
      }else if(n===3&&iw/ih<2.1&&ih/iw<2.1){
        const a=(iw-gap)*.57,d=(ih-gap)/2;
        put(0,0,0,a,ih);put(1,a+gap,0,iw-gap-a,d);put(2,a+gap,d+gap,iw-gap-a,d);
      }else{
        const cols=iw>2.1*ih?n:ih>2.1*iw?1:2;
        const rows=Math.ceil(n/cols),a=(iw-(cols-1)*gap)/cols,d=(ih-(rows-1)*gap)/rows;
        for(let i=0;i<n;i++)put(i,(i%cols)*(a+gap),Math.floor(i/cols)*(d+gap),a,d);
      }
      if(style==='polaroid'){
        const phrase=page.version===3?'a small moment':b.kind==='near'?'a little detour':b.kind==='hero'?'out for a walk':'bits of the day';
        text(phrase,w*.5,h-foot*.27,Math.min(51,foot*.73),hand,p.ink,'center',400,w*.83);
        tape(w*.56,3,Math.min(181,w*.48),43,3,1);
      }
      if(style==='collage'){
        tape(w*.19,15,Math.min(231,w*.48),Math.min(60,h*.14),-19);
        if(w>410)tape(w*.91,h-14,Math.min(w*.25,141),39,-22,1);
      }
      if(style==='portrait'){
        ctx.strokeStyle=p.ink;ctx.lineWidth=1.5;ctx.strokeRect(pad*.70,pad*.70,w-pad*1.4,h-pad*1.4);
      }
    }
    function ticket(b){
      const {w,h,style}=b;
      const stub=style==='stub', cafe=style==='cafe';
      const ink=stub?p.paper:p.deep,base=stub?p.deep:cafe?cream:p.light;
      const split=w*.72;
      ctx.save();shade(9,6);box(0,0,w,h,base);ctx.restore();
      for(let y=8;y<h;y+=16){dot(0,y,4.5,p.paper);dot(w,y,4.5,p.paper)}
      ctx.strokeStyle=ink;ctx.lineWidth=1.5;ctx.strokeRect(12,10,w-24,h-20);
      line(split,10,split,h-10,ink,1.7,[5,5]);
      dot(split,0,11,p.paper);dot(split,h,11,p.paper);
      const caption=cafe?'S O U V E N I R':stub?'TRIPMATE   /   PASS':'T R A V E L   T I C K E T';
      text(caption,26,h*.26,17,mono,ink,'left',700,split-48);
      max2(page.place||'旅途纪念',24,h*.62,Math.min(39,h*.28),split-45,song,ink,700);
      text(date||'FIELD NOTES',26,h*.84,Math.min(24,h*.16),mono,ink,'left',700,split-40);
      const cx=(split+w)/2;
      if(cafe){
        stamped(cx-3,h*.49,Math.min(w*.105,h*.34),-13,'旅 行',p.stamp,p.rust);
      }else{
        text(page.date?date.slice(-2):'TM',cx-2,h*.51,Math.min(64,h*.43),mono,stub?p.paper:p.rust,'center',700,w*.19);
        const strips=[2,5,2,3,1,2,6,3,1,2,3,3,5,2,4,1];
        let x=cx-43;
        for(const size of strips){box(x,h*.6,size,h*.2,ink);x+=size+2.5}
      }
    }
    function route(b){
      const {w,h,style}=b,names=page.stops.map(s=>s.trim()).filter(Boolean);
      if(!names.length){ink(w/2,h/2,w*.88,h*.76,-6);return}
      const vertical=h>w*1.17, count=names.length;
      if(style==='list'){
        const lines=vertical||h>=125;
        if(lines){
          names.forEach((word,i)=>{
            const step=h/count,y=step*i;
            line(0,y,w,y,p.deep+'77',1.6);
            const stacking=w<223;
            text('0'+(i+1),1,y+step*(stacking ? .34 : .65),Math.min(step*.4,21),mono,p.rust,'left',700);
            max2(word,stacking?0:52,y+step*(stacking ? .80 : .65),Math.min(step*.43,31),stacking?w:w-56,song,p.ink,600);
          });
          line(0,h,w,h,p.deep,1.8);return;
        }
      }
      if(vertical){
        const points=names.map((word,i)=>({x:style==='route'?[.28,.66,.40][i]*w:w*.43,y:(i+.22)*h/count}));
        ctx.beginPath();
        points.forEach(({x,y},i)=>{
          if(!i)ctx.moveTo(x,y);
          else{
            const q=points[i-1];
            ctx.bezierCurveTo(q.x-w*.36,q.y+39,x+w*.43,y-42,x,y);
          }
        });
        ctx.strokeStyle=p.rust;ctx.lineWidth=3;ctx.setLineDash([7,7]);ctx.stroke();ctx.setLineDash([]);
        points.forEach(({x,y},i)=>{
          dot(x,y,17,p.paper);dot(x,y,11,p.deep);dot(x,y,4,cream);
          const ty=y+Math.min(49,h/count*.52),fontSize=Math.min(27,h/count*.32);
          const width=Math.min(w-9,fontSize*Array.from(names[i]).length+14);
          box(w*.5-width/2,ty-fontSize,width,fontSize+7,p.paper);
          max2(names[i],w*.5,ty,fontSize,w-17,kaiti,p.ink,600,'center');
        });
      }else{
        const gap=w/count;
        const points=names.map((label,i)=>({x:gap*(i+.5),y:h*(style==='route'?[.4,.19,.34][i]:.32)}));
        if(count>1){
          ctx.beginPath();ctx.moveTo(points[0].x,points[0].y);
          for(let i=1;i<count;i++){
            const a=points[i-1],d=points[i];
            if(style==='route')ctx.bezierCurveTo(a.x+gap*.32,a.y-h*.46,d.x-gap*.28,d.y+h*.42,d.x,d.y);
            else ctx.lineTo(d.x,d.y);
          }
          ctx.strokeStyle=p.rust;ctx.lineWidth=3;ctx.setLineDash(style==='route'?[7,6]:[]);ctx.stroke();ctx.setLineDash([]);
        }
        points.forEach(({x,y},i)=>{
          dot(x,y,13,p.deep);dot(x,y,5,p.paper);
          max2(names[i],x,y+Math.min(51,h*.5),Math.min(29,h*.34),gap-8,kaiti,p.ink,600,'center');
        });
      }
    }
    function decoration(b){
      const {w,h,style}=b;
      if(style==='sticker')sticker(w/2,h/2,Math.min(w,h*1.65));
      if(style==='stamp')stamped(w/2,h/2,Math.min(w,h)*.485,-7,md,p.stamp,p.rust);
      if(style==='tape'||style==='accent')tape(w/2,h/2,w,Math.min(h,w/4),0,Number(style==='accent'));
      if(style==='ink')ink(w/2,h/2,w,h,0);
      if(style==='stars'){
        spark(w*.2,h*.51,Math.min(w,h)*.28,p.rust);
        spark(w*.6,h*.25,Math.min(w,h)*.20,p.leaf);
        spark(w*.77,h*.69,Math.min(w,h)*.16,p.rust);
      }
    }
    try{
      background();
      for(const b of result.blocks){
        // 让撕边、纸纤维和印泥的随机数只依赖当前块，换一枚邮戳不会重画别处的撕边。
        const seed=Array.from(b.id).reduce((s,ch)=>(s*31+ch.codePointAt(0))>>>0,357);
        ({rip,tape,sticker,stamped}=J.paint(ctx,p,seed,scale,assets));
        ctx.save();
        try{
          ctx.translate(b.x+b.w/2,b.y+b.h/2);ctx.rotate(radians(b.a));ctx.translate(-b.w/2,-b.h/2);
          if(photoKinds.includes(b.kind))photoSet(b);
          if(b.kind==='head')heading(b);
          if(b.kind==='first'||b.kind==='last')paragraph(b);
          if(b.kind==='pass')ticket(b);
          if(b.kind==='path')route(b);
          if(b.kind==='decor')decoration(b);
        }finally{ctx.restore()}
      }
      ctx.save();ctx.scale(1,1440/1350);texture(.18);ctx.restore();
      const ids=Array.isArray(selection)?selection:[selection];
      for(const b of result.blocks.filter(b=>ids.includes(b.id))){
        ctx.save();
        ctx.translate(b.x+b.w/2,b.y+b.h/2);ctx.rotate(radians(b.a));
        ctx.strokeStyle='#fffdfa';ctx.lineWidth=5;ctx.strokeRect(-b.w/2,-b.h/2,b.w,b.h);
        ctx.lineWidth=3;ctx.strokeStyle='#225c54';ctx.setLineDash([12,7]);ctx.strokeRect(-b.w/2,-b.h/2,b.w,b.h);
        ctx.restore();
      }
    }finally{ctx.restore()}
    return result;
  }
  Object.assign(C,{draw,local,world,pick});
})(globalThis.TripComposer,globalThis.TripJournal);
