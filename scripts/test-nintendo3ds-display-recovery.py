#!/usr/bin/env python3
"""Execute the patched upstream display functions with bounded GPU doubles, without games or network."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import uuid

ROOT = Path(__file__).resolve().parents[1]
REVISION = 'fbd3fb02f71e5f9ed5134037fd59bad96c7d2b8a'
CPP = 'src/video_core/renderer_vulkan/renderer_vulkan.cpp'
HEADER = 'src/video_core/renderer_vulkan/renderer_vulkan.h'
PATCH = ROOT / 'nintendo3dscore/patches/azahar-2126.0-vulkan-display-unavailable.patch'
CPP_BLOB = '1fc098270732d1769793140461ea9fcda64a46dc'


def execute(args, cwd, log):
    result = subprocess.run([str(v) for v in args], cwd=cwd, capture_output=True, timeout=60)
    log.write_bytes(result.stdout + result.stderr)
    if result.returncode:
        raise RuntimeError('Display contract failed; inspect ' + str(log))
    return result.stdout


def function(text, signature):
    start = text.index(signature)
    opening = text.index('{', start)
    depth = 1
    for index in range(opening + 1, len(text)):
        depth += (text[index] == '{') - (text[index] == '}')
        if depth == 0:
            return text[start:index + 1]
    raise ValueError('Unterminated actual upstream function')


PREAMBLE = r'''
#include <algorithm>
#include <array>
#include <cstdint>
#include <stdexcept>
#include <iostream>
using u32=uint32_t;using PAddr=uint32_t;using f32=float;
#define LOG_TRACE(...) ((void)0)
#define ASSERT(value) do { if(!(value))throw std::runtime_error("upstream assertion"); } while(false)
struct Counts {int draws=0,clears=0,ends=0,flushes=0,presents=0,finishes=0,waits=0;};
static Counts counts;
namespace vk {
struct Offset {int x,y;};struct Extent {u32 width,height;};
struct Rect2D {Offset offset;Extent extent;};
union ClearColorValue {std::array<float,4> float32;};
union ClearValue {ClearColorValue color;};
struct RenderPassBeginInfo {int renderPass;int framebuffer;Rect2D renderArea;u32 clearValueCount;const ClearValue* pClearValues;};
enum class SubpassContents {eInline};
struct CommandBuffer {
 void beginRenderPass(const RenderPassBeginInfo& info,SubpassContents){
  ASSERT(info.renderPass==9&&info.framebuffer==8&&info.clearValueCount==1);
  ASSERT(info.renderArea.extent.width>0&&info.renderArea.extent.height>0);
  ASSERT((info.pClearValues->color.float32==std::array{0.f,0.f,0.f,1.f}));counts.clears++;
 }
 void endRenderPass(){counts.ends++;}
};
}
namespace Settings {struct Option {float value=0;float GetValue()const{return value;}};
struct Values {Option use_skip_duplicate_frames,bg_red,bg_green,bg_blue;};inline Values values;}
namespace Core::PerfStats {inline bool game_frames_updated=true;}
namespace Layout {struct FramebufferLayout {u32 width=400,height=240;};}
namespace Pica {struct FramebufferConfig {u32 address_right1=10,address_right2=20,active_fb=0,address_left1=30,address_left2=40,stride=800;};
inline u32 BytesPerPixel(int){return 2;}}
namespace Vulkan {
struct Frame {u32 width=400,height=240;int framebuffer=8,render_ready=1;};
struct Texture {int image_view=4;};
struct ScreenInfo {Texture texture;int image_view=0;std::array<float,4> texcoords{};};
struct DisplayConfig: Pica::FramebufferConfig {int color_format=0;};
struct Rasterizer {bool available=true;int calls=0;
 bool AccelerateDisplay(const Pica::FramebufferConfig&,PAddr,u32,ScreenInfo& info){calls++;if(available)info.image_view=7;return available;}}
;
struct Scheduler {void Finish(){counts.finishes++;}void Flush(int){counts.flushes++;}
 template<class F>void Record(F&& call){call(vk::CommandBuffer{});}};
struct RenderManager {void EndRendering(){}};
struct PresentWindow {Frame frame;
 Frame* GetRenderFrame(){return &frame;}void WaitPresent(){counts.waits++;}
 void RecreateFrame(Frame* target,u32 w,u32 h){target->width=w;target->height=h;}
 int Renderpass(){return 9;}void Present(Frame*){counts.presents++;}};
struct RendererVulkan {
 Rasterizer rasterizer;Scheduler scheduler;RenderManager renderpass_cache;vk::ClearColorValue clear_color;
 bool secondaryWindowEnabled=false,isSecondaryWindow=false,screenRendered=false;
 void DrawScreens(Frame*,const Layout::FramebufferLayout&,bool){counts.draws++;}
 RETURN LoadFBToScreenInfo(const Pica::FramebufferConfig&,ScreenInfo&,bool);
 void RenderToWindow(PresentWindow&,const Layout::FramebufferLayout&,bool EXTRA);
};
}
'''

BODY = r'''
int main(){
 using namespace Vulkan;
 RendererVulkan renderer;PresentWindow window;Layout::FramebufferLayout layout;
 Pica::FramebufferConfig config;ScreenInfo info;
 renderer.rasterizer.available=false;
 BASELINE_OR_CANDIDATE
 std::cout<<"DISPLAY_FUNCTION_CONTRACT_PASS\n";
}
'''

BASELINE = r'''
 renderer.rasterizer.available=true;
 renderer.LoadFBToScreenInfo(config,info,false);ASSERT(info.image_view==7);
 Settings::values.use_skip_duplicate_frames.value=1;Core::PerfStats::game_frames_updated=true;
 renderer.RenderToWindow(window,layout,false);
 ASSERT(counts.draws==1&&counts.presents==1&&counts.flushes==1&&counts.clears==0);
 renderer.RenderToWindow(window,layout,false);ASSERT(counts.presents==1&&counts.draws==1);
 counts={};renderer.rasterizer.calls=0;renderer.rasterizer.available=false;
 bool refused=false;try {renderer.LoadFBToScreenInfo(config,info,false);}
 catch(const std::runtime_error&){refused=true;}
 ASSERT(refused&&renderer.rasterizer.calls==1&&counts.presents==0);
'''

CANDIDATE = r'''
 ASSERT(!renderer.LoadFBToScreenInfo(config,info,false));
 Settings::values.use_skip_duplicate_frames.value=1;Core::PerfStats::game_frames_updated=false;
 renderer.RenderToWindow(window,layout,false,false);
 ASSERT(counts.draws==0&&counts.clears==1&&counts.ends==1&&counts.flushes==1&&counts.presents==1);
 ASSERT(renderer.screenRendered);
 for(int i=0;i<3;i++)renderer.RenderToWindow(window,layout,false,false);
 ASSERT(counts.presents==4&&counts.draws==0&&counts.clears==4);
 renderer.rasterizer.available=true;
 ASSERT(renderer.LoadFBToScreenInfo(config,info,false)&&info.image_view==7);
 Core::PerfStats::game_frames_updated=true;
 renderer.RenderToWindow(window,layout,false,true);
 ASSERT(counts.presents==5&&counts.draws==1&&counts.clears==4);
 renderer.RenderToWindow(window,layout,false,true);
 ASSERT(counts.presents==5&&counts.draws==1);
 layout.width=800;layout.height=480;Core::PerfStats::game_frames_updated=true;
 renderer.RenderToWindow(window,layout,false,false);
 ASSERT(counts.presents==6&&counts.clears==5&&counts.waits==1&&counts.finishes==1);
 config.stride=801;bool bad_stride_refused=false;
 try{renderer.LoadFBToScreenInfo(config,info,false);}catch(const std::runtime_error&){bad_stride_refused=true;}
 ASSERT(bad_stride_refused);
'''


def main(args):
    output=args.output.resolve()
    if output.exists() or output==output.parent or output.is_relative_to(ROOT):
        raise ValueError('Fresh private external output directory required')
    output.mkdir(parents=True)
    source=args.source_root.resolve()
    originals={path:execute(['git','show',REVISION+':'+path],source,output/(Path(path).name+'.read.log'))
               for path in (CPP,HEADER)}
    blob=originals[CPP]
    if hashlib.sha1(b'blob '+str(len(blob)).encode()+b'\0'+blob).hexdigest()!=CPP_BLOB:
        raise ValueError('Exact known renderer source required')
    copied=output/'source'
    for path,raw in originals.items():
        target=copied/path;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(raw)
    execute(['git','apply','--check',PATCH],copied,output/'patch-check.log')
    execute(['git','apply',PATCH],copied,output/'patch-apply.log')
    for name,text,ret,extra,body in (
        ('baseline',originals[CPP].decode('utf-8'),'void','',BASELINE),
        ('candidate',(copied/CPP).read_text('utf-8'),'bool',',bool framebuffer_ready',CANDIDATE)):
        # Compile the actual upstream functions after applying the distributable patch.
        functions=function(text,ret+' RendererVulkan::LoadFBToScreenInfo')+'\n'+function(text,'void RendererVulkan::RenderToWindow')
        fixture=PREAMBLE.replace('RETURN',ret).replace(' EXTRA',extra)
        # The minimal double retains only fields consumed by the extracted functions.
        fixture=fixture.replace('stride=800;','stride=800;int color_format=0;')
        path=output/(name+'.cpp');path.write_text(fixture+'\nnamespace Vulkan {\n'+functions+'\n}\n'+BODY.replace('BASELINE_OR_CANDIDATE',body),encoding='utf-8')
        binary=output/name
        execute([args.compiler,'--target=aarch64-none-linux-android26','-static-libstdc++','-std=c++20',
                 '-Wall','-Wextra','-Werror',path,'-o',binary],output,output/(name+'-compile.log'))
        adb=[args.adb,'-s',args.serial]
        remote='/data/local/tmp/emuorbit-display-contract-'+uuid.uuid4().hex
        execute([*adb,'shell','mkdir',remote],output,output/(name+'-mkdir.log'))
        try:
            execute([*adb,'push',binary,remote+'/'+name],output,output/(name+'-push.log'))
            execute([*adb,'shell','chmod','700',remote+'/'+name],output,output/(name+'-chmod.log'))
            execute([*adb,'shell',remote+'/'+name],output,output/(name+'-result.log'))
        finally:
            execute([*adb,'shell','rm',remote+'/'+name],output,output/(name+'-remove.log'))
            execute([*adb,'shell','rmdir',remote],output,output/(name+'-rmdir.log'))
    result={'status':'PASS','source_revision':REVISION,'source_blob':CPP_BLOB,
            'patch_sha256':hashlib.sha256(PATCH.read_bytes()).hexdigest(),
            'scope':'Actual upstream function bodies with bounded GPU doubles: prior assertion, safe output clear without sampled image, repeated failure, valid recovery, resize and unchanged stride guard; not Android driver/gameplay/save qualification'}
    (output/'result.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print('DISPLAY_RECOVERY_CONTRACT_PASS')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root',type=Path,required=True)
    parser.add_argument('--compiler',type=Path,required=True)
    parser.add_argument('--adb',type=Path,required=True)
    parser.add_argument('--serial',required=True)
    parser.add_argument('--output',type=Path,required=True)
    main(parser.parse_args())
