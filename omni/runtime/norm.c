#include <stdint.h>
#include <stddef.h>
#if defined(__aarch64__) && defined(__linux__)
#include <arm_neon.h>
#include <asm/hwcap.h>
#include <sys/auxv.h>
#endif
int taishan(void){
#if defined(__aarch64__) && defined(__linux__)
    if (getauxval(AT_HWCAP)&HWCAP_CPUID){
        unsigned long id;
        __asm__ volatile("mrs %0, midr_el1":"=r"(id));
        return (id & 0xff0ffff0UL)==0x480fd010UL;
    }
#endif
    return 0;
}
#if defined(__aarch64__) && defined(__linux__)
static inline float32x4_t convert(uint32x4_t x){
    float32x4_t scaled=vdivq_f32(vcvtq_f32_u32(x),vdupq_n_f32(255.f));
    return vmulq_n_f32(vsubq_f32(scaled,vdupq_n_f32(0.5f)),2.f);
}
#endif
void normalize(const uint8_t *restrict in,float *restrict out,size_t n,
               const float *restrict table,int mode){
    size_t i=0;
    if(mode==1){
        for(;i<n;i++) out[i]=table[in[i]];
        return;
    }
#if defined(__aarch64__) && defined(__linux__)
    if(mode==2 && taishan()){
        for(;i+16<=n;i+=16){
            uint8x16_t bytes=vld1q_u8(in+i);
            uint16x8_t l=vmovl_u8(vget_low_u8(bytes)), h=vmovl_high_u8(bytes);
            vst1q_f32(out+i,convert(vmovl_u16(vget_low_u16(l))));
            vst1q_f32(out+i+4,convert(vmovl_high_u16(l)));
            vst1q_f32(out+i+8,convert(vmovl_u16(vget_low_u16(h))));
            vst1q_f32(out+i+12,convert(vmovl_high_u16(h)));
        }
    }
#endif
    for(;i<n;i++) out[i]=((float)in[i]/255.f-0.5f)*2.f;
}
