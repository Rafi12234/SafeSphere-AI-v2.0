// Keep authoritative decimal strings; never round provider events with binary floating point.
export function usd(value:string|null|undefined){
 if(value===null||value===undefined)return "Unavailable";
 if(!/^-?\d+(\.\d+)?$/.test(value))return "Unavailable";
 const negative=value.startsWith("-");
 const [whole,fraction=""]=value.replace(/^-/,"").split(".");
 const tail=fraction.replace(/0+$/,"").padEnd(2,"0");
 return (negative?"−":"")+"$"+whole.replace(/\B(?=(\d{3})+(?!\d))/g,",")+"."+tail;
}
export function validCap(value:string){
 return /^(?:0|[1-9]\d{0,8})(?:\.\d{1,12})?$/.test(value);
}
export function validPeriod(start:string,end:string){
 if(!/^\d{4}-\d{2}-\d{2}$/.test(start)||!/^\d{4}-\d{2}-\d{2}$/.test(end))return false;
 const a=Date.parse(start+"T00:00:00Z"),b=Date.parse(end+"T00:00:00Z");
 return Number.isFinite(a)&&Number.isFinite(b)&&b>a&&b-a<=366*86400000;
}
