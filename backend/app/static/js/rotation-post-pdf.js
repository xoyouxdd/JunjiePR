// Render locally with the browser's Chinese fonts. Only JPEG bytes and fixed
// drawing instructions enter the PDF stream, never user-supplied PDF syntax.
function postPdfFile(images,width,height){
  const parts=[];
  const offsets=[0];
  let size=0;
  function append(part){
    parts.push(part);
    size+=typeof part==='string'?part.length:part.size;
  }
  function object(body){
    offsets.push(size);
    append(offsets.length-1+' 0 obj\n'+body+'\nendobj\n');
  }
  append('%PDF-1.4\n');
  object('<< /Type /Catalog /Pages 2 0 R >>');
  const pages=images.map((_,i)=>(3+i*2)+' 0 R').join(' ');
  object(`<< /Type /Pages /Count ${images.length} /Kids [${pages}] >>`);
  const contentId=3+images.length*2;
  for(const image of images){
    const imageId=offsets.length+1;
    object(`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 842 595] /Resources << /XObject << /Sheet ${imageId} 0 R >> >> /Contents ${contentId} 0 R >>`);
    offsets.push(size);
    append(`${imageId} 0 obj\n<< /Type /XObject /Subtype /Image /Width ${width} /Height ${height} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${image.size} >>\nstream\n`);
    append(image);
    append('\nendstream\nendobj\n');
  }
  const commands='q 842 0 0 595 0 0 cm /Sheet Do Q\n';
  object(`<< /Length ${commands.length} >>\nstream\n${commands}endstream`);
  const xref=size;
  append(`xref\n0 ${offsets.length}\n0000000000 65535 f \n`);
  for(const offset of offsets.slice(1))append(String(offset).padStart(10,'0')+' 00000 n \n');
  append(`trailer\n<< /Size ${offsets.length} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`);
  return new Blob(parts,{type:'application/pdf'});
}

async function downloadPostPdf(report,day,current){
  const canvas=document.createElement('canvas');
  canvas.width=842*3;
  canvas.height=595*3;
  const ctx=canvas.getContext('2d');
  ctx.scale(3,3);
  function text(value,x,y,size,width,color='#172d42',weight=400){
    ctx.fillStyle=color;
    ctx.font=weight+' '+size+'px "Microsoft YaHei", "PingFang SC", sans-serif';
    ctx.fillText(value,x,y,width);
  }
  function rect(x,y,width,height,color){
    ctx.fillStyle=color;
    ctx.fillRect(x,y,width,height);
  }
  const pages=[];
  const limit=16;
  for(let i=0;i<report.sections.length;i+=3){
    const columns=report.sections.slice(i,i+3);
    const count=Math.max(...columns.map(col=>col.rows.length));
    for(let offset=0;offset<count;offset+=limit){
      pages.push(columns.map(col=>({name:col.name,rows:col.rows.slice(offset,offset+limit)})).filter(col=>col.rows.length));
    }
  }
  const images=[];
  for(const [index,columns] of pages.entries()){
    if(!current())return;
    rect(0,0,842,595,'white');
    text('岗位交接记录',26,39,21,235,'#184558',700);
    text(report.title,258,38,12,550);
    const width=(790-(columns.length-1)*12)/columns.length;
    columns.forEach((column,i)=>{
      const x=26+i*(width+12);
      rect(x,62,width,29,'#184558');
      text(column.name,x+8,81,12,width-16,'white',700);
      rect(x,91,width,23,'#eaf1f5');
      report.headers.forEach((h,j)=>text(h,x+5+j*width/4,106,9,width/4-9,'#234556',600));
      column.rows.forEach((row,k)=>{
        const y=114+26*k;
        if(k%2===0)rect(x,y,width,26,'#f3f7fa');
        row.cells.forEach((v,j)=>text(v,x+5+j*width/4,y+(j?17:12),10,width/4-8));
        text(row.pid,x+5,y+22,7.5,width/4-8,'#526679');
      });
    });
    text(report.warning,26,544,9,780,'#984317');
    text('按系统生效时间记录，现场走动和交接可能稍晚。时长为本次在岗时长，更名时分段，同秒转出不计在岗。',26,562,9,730);
    text('FZ 团队工作台 · 轮岗记录',26,578,9,540,'#526679');
    text((index+1)+' / '+pages.length,765,578,9,55);
    const image=await new Promise(resolve=>canvas.toBlob(resolve,'image/jpeg',0.95));
    if(!image)throw Error('页面生成失败');
    images.push(image);
  }
  if(!current())return;
  const file=postPdfFile(images,canvas.width,canvas.height);
  const link=document.createElement('a');
  link.href=URL.createObjectURL(file);
  link.download=day+'-岗位交接记录.pdf';
  link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),60000);
}
