"use client";
import { useEffect } from "react";
export default function Copilot(){
 useEffect(()=>{
  if(document.querySelector("script[data-solo-copilot]"))return;
  const script=document.createElement("script");script.type="module";script.src="/api/crm/ai/widget.js";
  script.dataset.soloCopilot="";script.dataset.base="/api/crm/ai";document.body.appendChild(script);
 },[]);
 return null;
}
