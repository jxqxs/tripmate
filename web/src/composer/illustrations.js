// Small paper-cut illustrations for empty slots. They do not depict verified locations.
// The plus sign and photo prompt are editor overlays, excluded from PNG and print.
(function(C){
  C.illustrate=function(c,p,w,h,kind,hint){
    c.save();c.beginPath();c.rect(0,0,w,h);c.clip();
    c.scale(w/600,h/400);
    let seed=6143;
    const r=()=>((seed=Math.imul(1664525,seed)+1013904223>>>0)/4294967296);
    const rect=(x,y,l,b,f)=>{c.fillStyle=f;c.fillRect(x,y,l,b)};
    const poly=(pts,f)=>{c.beginPath();pts.forEach(([x,y])=>c.lineTo(x,y));c.closePath();c.fillStyle=f;c.fill()};
    const path=(pts,f,l=2)=>{c.beginPath();pts.forEach(([x,y])=>c.lineTo(x,y));c.strokeStyle=f;c.lineWidth=l;c.stroke()};
    const oval=(x,y,a,b,f,t=0)=>{c.beginPath();c.ellipse(x,y,a,b,t,0,Math.PI*2);c.fillStyle=f;c.fill()};
    const circle=(x,y,d,f)=>oval(x,y,d,d,f);
    const ink='#28453f',paper='#fff4d6',clay='#b35338',blue='#304b62',ochre='#db9e52';
    function ring(x,y,a,b,f,l=2){c.beginPath();c.ellipse(x,y,a,b,0,0,Math.PI*2);c.strokeStyle=f;c.lineWidth=l;c.stroke()}
    function curve(x,y,x1,y1,x2,y2,x3,y3,f,l){c.beginPath();c.moveTo(x,y);c.bezierCurveTo(x1,y1,x2,y2,x3,y3);c.strokeStyle=f;c.lineWidth=l;c.stroke()}
    function bird(x,y,q,f){path([[x-q,y-4],[x-4,y-1],[x,y+4],[x+6,y-3],[x+q,y-7]],f,2.3)}
    function local(fn){c.save();c.translate(300,200);c.scale(Math.min(1,h*1.5/w),Math.min(1,w/(1.5*h)));c.translate(-300,-200);fn();c.restore()}
    c.lineCap='round';c.lineJoin='round';
    rect(0,0,600,400,p.light);
    if(kind==='river'||kind==='street'){
      rect(0,0,600,400,'#bfdbce');
      oval(448,99,51,51*w/h/1.5,'#f2bb69');
      for(let i=0;i<14;i++)rect(r()*540,33+r()*94,28+r()*98,1+r()*3,'#fffadd9d');
      for(let x=-15;x<612;){
        const b=26+r()*49, y=106+r()*69,col=['#719a8d','#d4ae78','#efe0bc','#d09165'][Math.floor(r()*4)];
        rect(x,y,b,206-y,col);poly([[x-2,y],[x+b*.45,y-14],[x+b+2,y]],ink);
        for(let j=x+8;j<x+b-7;j+=12)for(let f=y+10;f<193;f+=18)rect(j,f,4,9,ink+'9e');
        x+=b+2;
      }
      rect(0,198,600,210,'#75a49b');
      for(let i=0;i<60;i++){
        let x=r()*600;rect(x,202,4+r()*12,r()*86,r()<.4?'#fbda8552':'#355c5657')
      }
      for(let i=0;i<109;i++){let x=r()*600,y=206+192*r();rect(x,y,r()*71,1+r()*2,r()<.6?'#ffedb283':'#2859535a')}
      if(kind==='river'){
        const pts=[[0,184],[600,184],[600,256],[522,256]];
        for(let x=522;x>=78;x-=3)pts.push([x,256-55*Math.sqrt(Math.max(0,1-((x-300)/222)**2))]);
        pts.push([0,256]);poly(pts,ink);rect(0,188,600,5,'#e3b169');
        path([[0,162],[600,162]],ink,4);
        for(let x=0;x<611;x+=20){rect(x,162,3,23,ink);path([[x,162],[x+20,183]],ink,1.5)}
        for(const x of [74,214,391,530]){
          rect(x-2,114,4,71,ink);rect(x-6,133,12,5,ink);
          circle(x,122,8,paper);rect(x-9,111,18,4,ink);rect(x-2,106,4,5,ink);
        }
        for(let i=0;i<12;i++){circle(r()*63-12,132+70*r(),14+17*r(),i%3?'#386355':'#587859');circle(590+r()*28,131+64*r(),24+16*r(),ink)}
      }else{
        poly([[0,400],[235,194],[350,194],[600,400]],'#ceae88');
        path([[73,400],[254,194]],paper,3);path([[532,400],[330,194]],paper,3);
      }
      bird(213,55,15,ink);bird(177,43,9,ink);bird(245,71,12,ink);
    }else if(kind==='night'){
      rect(0,0,600,400,'#192744');rect(0,242,600,180,'#314564');
      for(let j=0;j<126;j++)circle(600*r(),r()*204,r()*1.2+.4,'#fbe5b3c5');
      oval(463,76,34,Math.min(65,34*w/h/1.5),'#ffdfa1');
      for(let i=0;i<19;i++)rect(310+r()*232,65+r()*49,27+r()*63,1.6,'#ffd29453');
      for(let layer=0;layer<2;layer++){
        for(let x=-30;x<600;){
          const bw=13+r()*35,y=layer===0?94+r()*107:160+r()*48;
          const f=layer?'#122139':'#2e4360';
          rect(x,y,bw,244-y,f);rect(x+bw*.2,y-6,bw*.6,10,f);
          if(r()>.73)rect(x+bw*.4,y-28,2,30,f);
          for(let a=x+5;a<x+bw-2;a+=6)for(let j=y+8;j<229;j+=10)
            if(r()<.35)rect(a,j,2.8,3.6,r()<.3?'#f7d18c':'#94a1b1');
          x+=bw+2;
        }
      }
      const bright='#e9a85e';
      rect(138,37,3,196,'#c9a47d');
      for(const [y,d] of [[62,4.8],[99,14],[176,25]]){
        circle(139.5,y,d,'#bf673c');oval(139.5,y-2,d,2,'#ffda9a');
        path([[139.5-d*.83,y+3],[139-d*.66,y+8],[139+d*.67,y+8],[139+d*.83,y+3]],'#734338',1.6);
      }
      path([[103,238],[139.5,176],[170,239]],'#ce9570',6);
      for(let i=0;i<136;i++){
        const y=245+r()*150;rect(r()*594,y,4+r()*44,r()*2+.7,r()<.16?'#ffd585a0':'#a8b4cb39')
      }
      for(let i=0;i<45;i++){const y=r()*143;rect(455-r()*(15+y*.4),244+y,3+r()*(17+y*.32),r()*1.9+.7,'#ffdf9bab')}
      for(let x=2;x<600;x+=8+5*r())rect(x,239,3+5*r(),2,bright);
      poly([[231,288],[350,288],[336,297],[250,297]],'#10192a');rect(252,277,67,11,'#edc793');
      for(let i=0;i<6;i++)rect(256+10*i,280,7,5,'#413c47');
      rect(267,273,43,4,'#10192a');rect(282,263,3,10,'#10192a');circle(283,263,2.3,paper);
      for(let j=0;j<6;j++)rect(170+14*j,295+3*j,43,1.6,'#fae0b390');
    }else if(kind==='coffee'){
      rect(0,0,600,400,'#d9a678');
      for(let x=0;x<601;x+=38)rect(x,0,13,400,'#a74f3d28');
      for(let y=12;y<400;y+=38)rect(0,y,600,14,'#ffe8ba38');
      local(()=>{
        c.save();c.translate(310,200);c.rotate(-.23);rect(-163,-152,311,286,'#f1d8ad');
        for(let x=-145;x<145;x+=13)rect(x,-139,5,260,'#fff0ce73');
        c.restore();
        oval(318,201,133,115,'#693d2b5c');circle(298,178,121,'#fff0cf');ring(298,178,109,109,'#95553a',2);
        c.save();c.translate(297,177);c.rotate(.42);
        oval(95,0,36,25,'#fff5d4');oval(98,0,22,13,'#aa754c');
        circle(0,4,93,'#caaa82');circle(0,0,93,'#fffbeb');circle(0,0,82,'#753c25');circle(3,3,75,'#ab5a2e');
        ring(0,0,61,60,'#da965b',5);path([[0,52],[0,-37]],paper,4);
        for(let i=0;i<5;i++)for(const sign of [-1,1])oval(sign*(14+i),31-i*15,16+i*1.5,6.7,'#ffe4b6',sign*-.51);
        oval(0,-46,6,13,paper,.2);c.restore();
        for(let j=0;j<8;j++){
          const a=123+13*j,y=60+40*Math.sin(j);
          oval(j<4?a:487,y+(j<4?145:33),12,7,'#71402a',.7*j);
        }
      });
    }else if(kind==='book'){
      rect(0,0,600,400,'#9da98a');
      for(let n=0;n<20;n++)rect(n*32,0,1,400,'#3442331c');
      local(()=>{
        c.save();c.translate(300,181);c.rotate(-.09);
        rect(-213,-116,426,254,'#413325');rect(-207,-122,414,248,'#98503b');
        rect(-199,-114,398,232,paper);
        for(const sign of [-1,1]){
          c.save();c.scale(sign,1);
          c.beginPath();c.moveTo(0,-105);c.quadraticCurveTo(95,-143,187,-124);c.lineTo(187,103);
          c.quadraticCurveTo(80,86,0,116);c.closePath();c.fillStyle=sign===1?'#fcf2d4':'#f0d7a9';c.fill();
          for(let j=0;j<15;j++){
            if(j===0||j===7)continue;
            curve(22,-88+12*j,65,-99+12*j,134,-104+12*j,145+r()*23,-101+12*j,'#775c4385',2);
          }c.restore();
        }
        path([[0,-102],[0,118]],'#94764a',2);
        c.rotate(.39);rect(3,-161,90,192,clay);rect(8,-154,80,180,'#fff2ca');
        for(let j=0;j<10;j++)rect(9+j*8,-149,4,5,clay);
        rect(19,-117,58,16,'#b55f3e');rect(18,-85,43,3,'#a78159');rect(18,-72,53,3,'#a78159');
        ring(52,-23,23,23,'#366059',3);path([[39,-15],[48,-30],[55,-21],[64,-33]],ink,3);c.restore();
      });
    }else{
      rect(0,0,600,400,'#eadcaa');
      for(let j=0;j<24;j++)oval(r()*610,r()*360,82,28,'#73885827',-.6);
      path([[83,415],[120,262],[166,142],[155,25],[179,-60]],ink,32);
      for(const [x,y,x2,y2] of [[109,246,421,-17],[149,153,23,47],[158,73,312,-67],[132,180,460,109],[165,92,58,-3],[349,111,566,20]]){
        path([[x,y],[x*.6+x2*.4,y*.45+y2*.55],[x2,y2]],ink,10);
        for(let j=0;j<17;j++){
          const u=.12+r()*.9,dx=x+(x2-x)*u,dy=y+(y2-y)*u;
          oval(dx-21+42*r(),dy-28+56*r(),19+13*r(),10+6*r(),['#345646','#5c774f','#8e9b53','#bf983f','#b66435'][Math.floor(r()*5)],r()*3);
        }
      }
      for(let j=0;j<28;j++)oval(155+r()*444,178+r()*194,8+r()*15,5,'#6b783d75',-.5);
      path([[203,317],[432,275],[590,299]],'#ffeab4af',5);
    }
    for(let n=0;n<1650;n++){let x=r()*600,y=r()*400;rect(x,y,.6+r()*3.2,.45+r()*.83,r()<.5?'#fff8cc40':'#39221525')}
    c.restore();
    if(!hint)return;
    c.save();
    const fs=Math.min(29,w*.72/(Array.from(hint).length+1.5),h*.125);
    const sw=fs*(Array.from(hint).length+2.8),sh=fs*1.86;
    const cx=w*.5,cy=h-sh*.9;
    c.fillStyle='#fffbedf3';c.fillRect(cx-sw/2,cy-sh/2,sw,sh);
    c.fillStyle=p.ink;c.textAlign='center';c.textBaseline='middle';
    c.font='500 '+fs+'px "Noto Sans CJK SC","Microsoft YaHei",sans-serif';
    c.fillText('＋ '+hint,cx,cy,sw*.94);
    c.restore();
  };
})(globalThis.TripComposer);
