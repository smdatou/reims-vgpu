# Exercise VideoToolbox on synthetic pixels before any codec. macOS system Ruby, no SDK.
require 'fiddle/import'
module CV
  extend Fiddle::Importer
  dlload *%w[CoreFoundation CoreVideo VideoToolbox].map{|n| "/System/Library/Frameworks/#{n}.framework/#{n}"}
  extern 'void* CFDictionaryCreateMutable(void*,long,void*,void*)'
  extern 'void CFDictionarySetValue(void*,void*,void*)'
  extern 'void CFRelease(void*)'
  extern 'int CVPixelBufferCreate(void*,size_t,size_t,unsigned int,void*,void*)'
  extern 'int CVPixelBufferLockBaseAddress(void*,unsigned long)'
  extern 'int CVPixelBufferUnlockBaseAddress(void*,unsigned long)'
  extern 'void* CVPixelBufferGetBaseAddressOfPlane(void*,size_t)'
  extern 'size_t CVPixelBufferGetBytesPerRowOfPlane(void*,size_t)'
  extern 'void* CVPixelBufferGetBaseAddress(void*)'
  extern 'size_t CVPixelBufferGetBytesPerRow(void*)'
  extern 'void* CVPixelBufferGetIOSurface(void*)'
  extern 'int VTPixelTransferSessionCreate(void*,void*)'
  extern 'int VTPixelTransferSessionTransferImage(void*,void*,void*)'
  extern 'void VTPixelTransferSessionInvalidate(void*)'
  def self.dict
    CFDictionaryCreateMutable(nil,0,import_symbol('kCFTypeDictionaryKeyCallBacks'),import_symbol('kCFTypeDictionaryValueCallBacks'))
  end
  def self.get(name)
    import_symbol(name)[0,8].unpack1('J')
  end
end
def checked(code)
  raise "system error #{code}" if code!=0
end
def make_buf(w,h,fmt,surf)
  d=CV.dict
  if surf
    value=CV.dict
    CV.CFDictionarySetValue(d,CV.get('kCVPixelBufferIOSurfacePropertiesKey'),value)
    CV.CFRelease(value)
  end
  result=Fiddle::Pointer.malloc(8)
  checked CV.CVPixelBufferCreate(nil,w,h,fmt.unpack1('N'),d,result)
  CV.CFRelease(d)
  result[0,8].unpack1('J')
end
def with_lock(b,mode)
  checked CV.CVPixelBufferLockBaseAddress(b,mode)
  begin
    yield
  ensure
    checked CV.CVPixelBufferUnlockBaseAddress(b,mode)
  end
end
def prepare(b,w,h,fmt,dest)
  with_lock(b,0) do
    if fmt=='BGRA'
      base=CV.CVPixelBufferGetBaseAddress(b)
      size=CV.CVPixelBufferGetBytesPerRow(b)
      row=([40,40,40,255].pack('C*')*(w/2))+([210,210,210,255].pack('C*')*(w/2))
      h.times{|i|base[i*size,w*4]=row}
    else
      [0,1].each do |p|
        base=CV.CVPixelBufferGetBaseAddressOfPlane(b,p)
        size=CV.CVPixelBufferGetBytesPerRowOfPlane(b,p)
        row=dest ? 91.chr*w : (p==0 ? 42.chr*(w/2)+202.chr*(w/2) : [100,158].pack('C*')*(w/2))
        (h>>p).times{|i|base[i*size,w]=row}
      end
    end
  end
end
def read_result(b,w,h)
  with_lock(b,1) do
    [0,1].map do |p|
      base=CV.CVPixelBufferGetBaseAddressOfPlane(b,p)
      size=CV.CVPixelBufferGetBytesPerRowOfPlane(b,p)
      y=(h>>p)/2
      [w/4,3*w/4].flat_map{|x|base[y*size+x,2].unpack('C*')}
    end
  end
end
$stdout.sync=true
[[true,true]].each do |insurf,outsurf|
  [[1152,648,"420v",960,540],[3200,1800,"420v",1152,648],[1280,720,"420v",1152,648],[1280,720,"BGRA",1152,648]].each do |w,h,fmt,dw,dh|
    result=Fiddle::Pointer.malloc(8)
    checked CV.VTPixelTransferSessionCreate(nil,result)
    t=result[0,8].unpack1('J')
    src=make_buf(w,h,fmt,insurf)
    dst=make_buf(dw,dh,'420v',outsurf)
    prepare(src,w,h,fmt,false)
    prepare(dst,dw,dh,'420v',true)
    code=CV.VTPixelTransferSessionTransferImage(t,src,dst)
    sleep 0.25
    data=read_result(dst,dw,dh)
    puts "#{insurf ? "io" : "mem"}->#{outsurf ? "io" : "mem"} #{fmt} #{w}x#{h}->420v #{dw}x#{dh} status=#{code} Y=#{data[0].values_at(0,2).join(",")} UV=#{data[1].first(2).join(",")}"
    CV.VTPixelTransferSessionInvalidate(t)
    [t,src,dst].each{|x|CV.CFRelease(x)}
  end
end
