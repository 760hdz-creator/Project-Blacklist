/* Project Blacklist: #included into live_draw_csv_emit's LD_DRAW_DUMP block (CMakeLists bl_patch_upstream),
 * right after the primary target is dumped. LD_DRAW_DUMP only read back colour target A, so an MRT pass
 * (Blacklist's G-buffer: ct=0x1F, A..D at 0x0CFB2400/4C00/7400/8800) could not show which plane a write
 * reaches. This dumps planes B..D of the same draw as ..._mrtN.ppm, matched like the draw path matches them
 * (location, offset and the clip size). */
          {   rsx_dsp_surface bl_msf;
              rsx_dsp_get_surface(&g.rsx, &bl_msf);
              const u32 bl_want = ld_rt_count(bl_msf.color_target);
              for (u32 bl_r = 1; bl_r < bl_want && bl_r < 4u; bl_r++)
                  for (u32 bl_i = 0; bl_i < g.n_surfaces; bl_i++) {
                      const surface_t* bl_s = &g.surfaces[bl_i];
                      if (bl_i == target || !bl_s->tex || bl_s->location != bl_msf.color_location[bl_r] ||
                          bl_s->offset != bl_msf.color_offset[bl_r] || bl_s->w != bl_msf.clip_w ||
                          bl_s->h != bl_msf.clip_h)
                          continue;
                      char bl_path[MAX_PATH * 2];
                      snprintf(bl_path, sizeof(bl_path), "%s\\draw_f%06u_i%04u_%08X_mrt%u.ppm", dir, frame, idx,
                               bl_s->offset, bl_r);
                      ld_dump_surface_ppm(bl_path, &g.surfaces[bl_i]);
                      break;
                  }
          }
