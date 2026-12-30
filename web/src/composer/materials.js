// 所有图形均为 Canvas 路径、线条和纸纹。页面和独立 PNG 共享这些函数。
(function(ns){
  'use strict';
  let paperNoise;
  const makeCanvas=(w,h)=>{
    if (typeof document!=='undefined') {
      const canvas=document.createElement('canvas');
      canvas.width=w; canvas.height=h; return canvas;
    }
    return ns.createCanvas(w,h); // 用于离线导出及 Node 测试
  };
  function paint(ctx,p,initialSeed=430,scaleFactor=1,assets={}){
    let seed=61;
  const pi=Math.PI, round=Math.round
  // 装饰图等比缩放，原点为传入的中心。传入已解码的透明 PNG 即可覆盖内置路径。
  function placed(img,x,y,w,h,angle){
    const iw=img.naturalWidth??img.width,ih=img.naturalHeight??img.height;
    if(!iw||!ih)throw new Error('替换素材尚未解码');
    const scale=Math.min(w/iw,h/ih);
    around(x,y,angle,()=>ctx.drawImage(img,-iw*scale/2,-ih*scale/2,iw*scale,ih*scale));
  }
  const hand='TmPencil, "Segoe Print", cursive', display='TmPrint,Georgia,serif'
  const kaiti='"Kaiti SC","STKaiti","KaiTi","Noto Serif CJK SC","Songti SC",serif'
  const song='"Songti SC",SimSun,"Noto Serif CJK SC",serif'
  const sans='"PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif'
  const mono='"Courier New",monospace'
  function rand(){seed=(Math.imul(seed,1664525)+1013904223)>>>0;return seed/4294967296}
  function box(x,y,w,h,c){ctx.fillStyle=c;ctx.fillRect(x,y,w,h)}
  function line(x,y,ex,ey,c,width=2,dash=[]){ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(ex,ey);ctx.lineWidth=width;ctx.strokeStyle=c;ctx.setLineDash(dash);ctx.stroke();ctx.setLineDash([])}
  function dot(x,y,r,c){ctx.fillStyle=c;ctx.beginPath();ctx.arc(x,y,r,0,pi*2);ctx.fill()}
  function around(x,y,a,draw){
    ctx.save();ctx.translate(x,y);ctx.rotate(a*pi/180);draw();ctx.restore()
  }
  function text(t,x,y,size,font,color,align="left",weight=400,max=1040){
    ctx.font=weight+" "+size+"px "+font;ctx.textBaseline="alphabetic";ctx.textAlign=align;ctx.fillStyle=color;ctx.fillText(t,x,y,max)
  }
  function typeFit(t,x,y,size,w,font,col,wt=400,align="left"){
    ctx.font=wt+" "+size+"px "+font
    let scale=Math.min(1,w/Math.max(1,ctx.measureText(t).width))
    text(t,x,y-(1-scale)*size*.27,size*scale,font,col,align,wt,w)
  }
  function grainLayer(){
    const g=makeCanvas(540,675)
    const b=g.getContext("2d"),buf=b.createImageData(540,675)
    for(let j=0;j<buf.data.length;j+=4){
      const v=rand()<.44?255:44
      buf.data[j]=v;buf.data[j+1]=v>100?v:37;buf.data[j+2]=v>100?245:17;buf.data[j+3]=round(rand()**2*27)
    }
    b.putImageData(buf,0,0)
    for(let j=0;j<1100;j++){
      let x=rand()*540,y=rand()*675
      b.beginPath();b.moveTo(x,y);b.lineTo(x+rand()*3.5-1.75,y+rand()*3-1.5);b.lineWidth=rand()*.82+.15
      b.strokeStyle=rand()<.6?"#54321036":"#ffffffa4";b.stroke()
    }
    return g
  }
  const grain=paperNoise || (paperNoise=grainLayer())
  seed=initialSeed
  function texture(strength){
    ctx.save();ctx.globalAlpha=strength
    for(let x=0;x<1080;x+=540)for(let y=0;y<1350;y+=675)ctx.drawImage(grain,x,y)
    ctx.restore()
  }
  function shade(blur=17,dy=6){ctx.shadowColor="#2c1f1444";ctx.shadowOffsetX=scaleFactor;ctx.shadowOffsetY=dy*scaleFactor;ctx.shadowBlur=blur*scaleFactor}
  function rip(x,y,w,h,c,angle=0){
    if(assets.memo&&(c==='#fffdf5'||c==='#fffbef')){
      around(x,y,angle,()=>ctx.drawImage(assets.memo,-15,-15,w+30,h+30));
      return;
    }
    around(x,y,angle,()=>{
      ctx.beginPath()
      let phases=[rand()*8,rand()*8]
      const segment=(x1,y1,x2,y2)=>{
        let dx=x2-x1,dy=y2-y1,len=Math.hypot(dx,dy)
        for(let j=0;j<len;j+=3){
          let v=(rand()-.5)*11+5*Math.sin(j/21+phases[0])+3*Math.cos(j/11+phases[1])
          ctx.lineTo(x1+j*dx/len-v*dy/len,y1+j*dy/len+v*dx/len)
        }
      }
      segment(0,0,w,0);segment(w,0,w,h);segment(w,h,0,h);segment(0,h,0,0);ctx.closePath()
      ctx.save();shade(4,2);ctx.lineWidth=5;ctx.strokeStyle="#fffaf0";ctx.stroke();ctx.restore()
      ctx.fillStyle=c;ctx.fill()
      ctx.clip()
      for(let k=0;k<w*h/95;k++){
        let x=rand()*w,y=rand()*h
        line(x,y,x+rand()*7-2,y+rand()*2,rand()>.5?"#ffffff4c":"#58381723",rand()*2)
      }
    })
  }
  function stamped(x,y,r,tilt,content,caption="TRAVEL NOTES",color=p.rust,waves=false){
    if(assets.stamp&&content==='旅 行')return placed(assets.stamp,x,y,2*r,2*r,tilt);
    around(x,y,tilt,()=>{
      ctx.scale(r/115,r/115);ctx.globalAlpha=.86
      if(waves)for(let n=0;n<4;n++){
        ctx.beginPath()
        for(let dx=-190;dx<-77;dx+=2)ctx.lineTo(dx,(n-1.5)*19+Math.sin(dx/21)*9)
        ctx.strokeStyle=color;ctx.lineWidth=3.2;ctx.stroke()
      }
      ;[[111,5],[103,1.5],[76,2]].forEach(([radius,thick])=>{
        ctx.strokeStyle=color;ctx.lineWidth=thick;ctx.beginPath();ctx.arc(0,0,radius,0,pi*2);ctx.stroke()
      })
      const arc=(s,sign)=>{
        Array.from(s).forEach((ch,i)=>around(0,0,(i-(s.length-1)/2)*10.8*sign,()=>{
          text(ch,0,sign===1?-82:96,21,mono,color,"center",700)
        }))
      }
      arc("T R I P M A T E",1);arc(caption,-1)
      ;[-1,1].forEach(side=>{dot(side*90,0,4.2,color);line(-66,side*27,66,side*27,color,2.5)})
      text(content,0,13,40,content==="旅 行"?song:mono,color,"center",700,143)
      for(let k=0;k<320;k++){
        let a=rand()*pi*2,b=Math.sqrt(rand())*115
        box(Math.cos(a)*b,Math.sin(a)*b,rand()*3,rand()*4,"#fffdf05f")
      }
    })
  }
  function sketch(x,y,w,color){
    around(x,y,-1.1,()=>{
      for(let k=0;k<3;k++){
        ctx.beginPath();ctx.moveTo(rand()*17,rand()*7)
        ctx.bezierCurveTo(w*.23,-10+rand()*5,w*.75,rand()*10,w-rand()*18,rand()*5+3)
        ctx.strokeStyle=color;ctx.lineCap="round";ctx.lineWidth=rand()*3+2;ctx.stroke()
      }
    })
  }
  function sprig(x,y,scale,a){
    around(x,y,a,()=>{
      ctx.scale(scale,scale)
      const stroke=(offset,width,c)=>{
        ctx.beginPath();ctx.moveTo(offset,0);ctx.bezierCurveTo(12+offset,-130,-35+offset,-226,-7+offset,-337)
        ctx.strokeStyle=c;ctx.lineWidth=width;ctx.lineCap="round";ctx.stroke()
      }
      const leaves=[[0,-47,69,121,35],[-1,-82,-69,145,40],[-6,-112,51,146,40],[-12,-153,-55,146,46],[-15,-187,49,134,43],[-17,-224,-45,112,36],[-16,-250,43,118,37],[-13,-279,-30,107,35],[-10,-305,18,88,31]]
      const shape=(w,len)=>{
        ctx.beginPath();ctx.moveTo(0,0);ctx.bezierCurveTo(w*.16,-len*.19,w*.86,-len*.49,0,-len)
        ctx.bezierCurveTo(-w*.82,-len*.61,-w*.36,-len*.34,0,0);ctx.closePath()
      }
      ctx.save();shade(8,6);stroke(1,17,"#fffbee")
      leaves.forEach(([u,v,dir,l,w])=>around(u,v,dir,()=>{shape(w,l);ctx.fillStyle="#fffbee";ctx.fill();ctx.lineJoin="round";ctx.strokeStyle="#fffbee";ctx.lineWidth=14;ctx.stroke()}))
      ctx.restore()
      stroke(0,4.8,"#775830")
      leaves.forEach(([u,v,dir,l,w],i)=>around(u,v,dir,()=>{
        shape(w,l);ctx.fillStyle=["#6d7e42","#899155","#425d37","#849250"][i%4];ctx.fill();ctx.clip()
        ctx.beginPath();ctx.moveTo(-1,-l);ctx.quadraticCurveTo(6,-l*.6,0,0);ctx.lineTo(-w,0);ctx.lineTo(-w,-l);ctx.fillStyle="#263f314d";ctx.fill()
        line(0,0,0,-l*.95,"#dac474",1.9)
        for(let j=3;j<12;j++){
          let vy=-l*j/14
          line(0,vy,w*.38,vy-l*.18,"#fbefad70",1.1);line(0,vy+3,-w*.35,vy-l*.16,"#d2d69784",1.4)
        }
        for(let j=0;j<120;j++)dot((rand()-.5)*w,-rand()*l,rand()*1.5,"#f9f0b041")
      }))
    })
  }
  function mailLabel(x,y,s,a){
    around(x,y,a,()=>{
      ctx.scale(s,s);ctx.save();shade(7,3);box(-129,-52,258,104,"#fff7da");ctx.restore()
      box(-122,-45,244,90,p.deep)
      text("PAR AVION",0,-1,37,mono,"#fffaf0","center",700)
      line(-91,9,91,9,"#fffaf0",1.5)
      text("A I R   M A I L",0,33,20,mono,"#fffaf0","center",700)
    })
  }
  // 图案均用同一组配色，背景的墨色低于相框和正文。
  function star(x,y,r,c,arms=4){
    ctx.beginPath();
    for(let j=0;j<arms*2;j++){
      const v=j%2?r*.33:r,a=j*pi/arms-pi/2;
      ctx.lineTo(x+v*Math.cos(a),y+v*Math.sin(a));
    }
    ctx.closePath(); ctx.fillStyle=c;ctx.fill();
  }
  function polygon(points,c,border='',thick=4){
    ctx.beginPath();
    points.forEach(([x,y])=>ctx.lineTo(x,y));ctx.closePath();ctx.fillStyle=c;ctx.fill();
    if(border){ctx.lineJoin='round';ctx.strokeStyle=border;ctx.lineWidth=thick;ctx.stroke()}
  }
  function oval(x,y,rx,ry,c,a=0){
    ctx.beginPath();ctx.ellipse(x,y,rx,ry,a,0,2*pi);ctx.fillStyle=c;ctx.fill();
  }
  function waves(x,y,w,h,c,thick=2,period=48){
    ctx.beginPath();
    for(let dx=0;dx<=w;dx+=3) ctx.lineTo(x+dx,y+Math.sin(dx*pi*2/period)*h);
    ctx.strokeStyle=c;ctx.lineWidth=thick;ctx.stroke()
  }
  function paper(pattern=true){
    box(0,0,1080,1350,p.paper);
    if(assets.paper&&pattern){
      ctx.drawImage(assets.paper,0,0,1080,1350);return
    }
    if(pattern){
      ctx.save();
      const faint=p.deep+'18';
      switch(p.id){
        case 'herb':
          for(let y=2;y<1350;y+=35)line(0,y,1080,y,faint,1.6);
          for(let x=2;x<1080;x+=35)line(x,0,x,1350,faint,1.6);
          break;
        case 'post':
          for(let y=2;y<1350;y+=45)line(0,y,1080,y,faint,1.6);
          line(83,0,83,1350,p.rust+'25',2);
          break;
        case 'linen':
          for(let x=2;x<1080;x+=9)line(x,0,x,1350,p.deep+'08',1.4);
          break;
        case 'sakura':
          for(let y=14;y<1350;y+=42)for(let x=17;x<1080;x+=42) dot(x,y,2.4,p.deep+'25');
          break;
        case 'tide':
          for(let y=5;y<1350;y+=30)waves(0,y,1080,5,p.leaf+'1b',1.9,100);
          break;
        case 'hike':
          ctx.strokeStyle=p.deep+'16';ctx.lineWidth=2;
          for(let t=40;t<2100;t+=22){
            ctx.beginPath();
            for(let a=0;a<pi*2;a+=.012){
              const r=t*(1+.056*Math.sin(a*5)+.06*Math.cos(a*7));
              ctx.lineTo(960+r*Math.cos(a),44+r*Math.sin(a)*1.2);
            }
            ctx.closePath();ctx.stroke()
          }
          break;
        case 'coffee':
          for(let x=16;x<1080;x+=58) box(x,0,19,1350,p.deep+'09');
          for(let y=16;y<1350;y+=58) box(0,y,1080,19,p.deep+'09');
          break;
        case 'night':
          for(let i=0;i<170;i++)star(rand()*1080,rand()*1350,rand()*7+1,p.deep+'20');
          break;
      }
      ctx.restore();
    }
    texture(pattern ? .84 : .48)
  }
  function tape(x,y,w,h,angle=0,style=0){
    const custom=style?assets.accent:assets.washi;
    if(custom){
      around(x,y,angle,()=>ctx.drawImage(custom,-w/2,-h/2,w,h));return
    }
    around(x,y,angle,()=>{
      ctx.translate(-w/2,-h/2);ctx.beginPath();ctx.moveTo(0,0);ctx.lineTo(w,0);
      for(let t=0;t<h;t+=4)ctx.lineTo(w-rand()*10,t);
      ctx.lineTo(w,h);ctx.lineTo(0,h);
      for(let t=h;t>0;t-=4)ctx.lineTo(rand()*10,t);
      ctx.closePath();ctx.clip();ctx.globalAlpha=.91;
      const cream='#fff6db';
      box(0,0,w,h,style?p.accent:p.leaf);
      if(style){
        if(['post','linen','night','tide'].includes(p.id)){
          for(let k=-2;k<w/23+4;k++)line(k*23,h,k*23+h*.58,0,cream+'aa',4)
        }else{
          for(let a=0;a<h;a+=19)for(let b=0;b<w;b+=19)dot(b+(a%38?8:0),a+3,3.5,cream)
        }
      }else switch(p.id){
        case 'post':
          box(0,0,w,h,cream);
          for(let k=-5;k<=w/34+4;k++)line(k*34,h+2,k*34+h*.6,-2,k%2?p.deep:p.rust,15);
          break;
        case 'sakura':
          for(let a=0;a<h;a+=30)for(let b=0;b<w;b+=30){
            const x=b+(a%60?15:0);
            for(let i=0;i<5;i++)dot(x+Math.cos(2*pi*i/5)*5,a+8+Math.sin(2*pi*i/5)*5,3.8,cream);
            dot(x,a+8,2,p.accent)
          }
          break;
        case 'night':
          for(let i=0;i<w/28;i++)star(19+i*28,(.32+.32*(i%2))*h,6+(i%3)*2,cream);
          break;
        case 'tide':
          for(let i=4;i<h+4;i+=13)waves(0,i,w,4,cream,3);
          break;
        case 'hike':
          for(let i=0;i<w;i+=38)polygon([[i,h*.78],[i+16,h*.18],[i+33,h*.78]],cream+'da');
          break;
        case 'coffee':
          for(let a=0;a<h;a+=22)box(0,a,w,10,cream+'66');
          for(let b=0;b<w;b+=22)box(b,0,10,h,cream+'66');
          break;
        case 'linen':
          line(0,h*.5,w,h*.5,cream,3,[11,8]);break;
        default: for(let k=-4;k<=w/24+4;k++)line(k*23,h,k*23+h*.58,0,cream+'b5',6);
      }
      for(let j=0;j<w*h/94;j++){
        const a=rand()*w,b=rand()*h;line(a,b,a+rand()*9,b+rand()*2-1,'#fff8e248',.9)
      }
    })
  }
  // 每种贴纸置于同一个 320 × 190 逻辑框内，供排版函数复用。
  function sticker(x,y,width,angle=0){
    if(assets.sticker)return placed(assets.sticker,x,y,width,width*.61,angle);
    around(x,y,angle,()=>{
      ctx.scale(width/320,width/320);
      const white='#fffaf0';
      if(p.id==='herb'){sprig(136,6,.687,-89);return}
      if(p.id==='post'){mailLabel(0,0,1.1,0);return}
      if(p.id==='linen'){
        around(0,0,-2,()=>{
          ctx.save();shade(8,4);box(-113,-62,226,124,'#e4d1ac');ctx.restore();
          box(-107,-56,214,112,white);
          text('memo',0,22,76,hand,p.deep,'center');
          polygon([[68,56],[107,56],[107,17]],'#e4d1ac');
          line(-76,-26,-76,-69,p.ink,5);line(-67,-52,-67,-69,p.ink,5);
          ctx.beginPath();ctx.arc(-71.5,-69,4.5,pi,2*pi);ctx.stroke()
        });return
      }
      if(p.id==='sakura'){
        line(-129,52,110,-44,white,16);line(-129,52,110,-44,'#6f443a',6);
        for(const [u,v,a] of [[-83,34,-2.2],[-26,-6,-1],[32,8,.55],[90,-38,.2]]){
          oval(u,v,35,14,white,a);oval(u,v,29,10,'#819568',a);
        }
        for(const [u,v,r] of [[-65,1,37],[57,-30,46],[3,30,34],[117,4,16]]){
          for(let layer=0;layer<2;layer++)for(let i=0;i<5;i++){
            const a=i*pi*.4+r;
            oval(u+r*.57*Math.cos(a),v+r*.57*Math.sin(a),r*.52+(1-layer)*5,r*.44+(1-layer)*5,layer?(i%2?'#f3aab4':'#ec91a2'):white,a)
          }
          dot(u,v,.29*r,p.rust);
          for(let i=0;i<7;i++)dot(u+r*.2*Math.cos(i),v+r*.2*Math.sin(i),r*.065,white)
        }
        return
      }
      if(p.id==='tide'){
        dot(51,-23,48,white);dot(51,-23,41,'#e47850');
        polygon([[0,-78],[0,25],[-82,25]],p.deep,white,7);
        polygon([[11,-67],[79,25],[11,25]],p.leaf,white,7);
        polygon([[-100,32],[104,32],[71,60],[-70,60]],p.deep,white,6);
        for(let n=0;n<2;n++){waves(-121,62+n*14,245,4,white,10,63);waves(-121,62+n*14,245,4,p.leaf,5,63)}
        return
      }
      if(p.id==='hike'){
        dot(44,-20,50,white);dot(44,-20,43,p.accent);
        polygon([[-131,55],[-35,-71],[22,-7],[54,-38],[131,55]],p.leaf,white,9);
        polygon([[-75,-18],[-35,-71],[5,-26],[-19,-31],[-34,-19],[-42,-35]],white);
        polygon([[-110,51],[-39,13],[-4,29],[57,-12],[128,52]],p.deep);
        for(const u of [-93,-65,87]){
          line(u,57,u,11,white,5);
          for(let j=0;j<3;j++)polygon([[u-14,47-j*14],[u,22-j*14],[u+14,47-j*14]],white)
        }
        return
      }
      if(p.id==='coffee'){
        ctx.save();shade(9,5);dot(-13,0,83,white);ctx.restore();
        dot(-13,0,76,p.kraft);dot(-13,0,70,white);
        oval(56,3,31,17,p.kraft);oval(56,3,24,12,white);
        dot(-13,0,61,p.pale);dot(-13,0,55,white);dot(-13,0,49,'#af663b');
        for(let i=0;i<4;i++){
          oval(-26,-22+i*12,13-i,6,'#fff2c8',.57);
          oval(0,-22+i*12,13-i,6,'#fff2c8',-.57)
        }
        line(-13,-28,-13,30,white,3);
        for(const [u,v,a] of [[97,-34,.6],[112,21,-.47],[-112,43,.4]])around(u,v,a,()=>{
          oval(0,0,22,14,white);oval(0,0,18,10,p.deep);waves(-14,0,28,2,p.pale,2,31)
        });
        return
      }
      dot(-5,0,86,white);dot(-5,0,80,p.deep);
      dot(-18,-2,51,'#f9d88e');dot(3,-19,48,p.deep);
      for(const [u,v,r] of [[5,-19,16],[25,25,10],[105,-12,24],[79,34,10],[-106,26,15],[-77,-63,10]]){
        star(u,v,r+4,white);star(u,v,r,p.accent)
      }
    })
  }
  return {box,line,dot,around,text,typeFit,paper,texture,rip,tape,sticker,stamped,shade,sketch,rand,hand,display,kaiti,song,sans,mono};
  }
  const assetSizes={paper:[1080,1350],sticker:[720,440],washi:[780,160],accent:[780,160],stamp:[540,540],memo:[860,520]};
  function drawMaterial(canvas,packId,kind){
    const p=ns.getPack(packId);
    if(!p||!Object.hasOwn(assetSizes,kind)) throw new Error('未知素材');
    [canvas.width,canvas.height]=assetSizes[kind];
    const ctx=canvas.getContext('2d'), scale=kind==='paper'?1:2;
    ctx.save();ctx.scale(scale,scale);
    const pen=paint(ctx,p,430,scale);
    if(kind==='paper')pen.paper();
    if(kind==='sticker')pen.sticker(180,110,320);
    if(kind==='washi'||kind==='accent')pen.tape(195,40,383,68,0,Number(kind==='accent'));
    if(kind==='stamp')pen.stamped(135,135,119,0,'旅 行',p.stamp,p.rust);
    if(kind==='memo')pen.rip(20,20,390,220,p.light);
    ctx.restore();return canvas
  }
  Object.assign(ns,{paint,drawMaterial,assetSizes});
})(globalThis.TripJournal ||= {});
