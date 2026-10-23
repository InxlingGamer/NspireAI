/* Linked into every Windows (MSYS2) build by scripts/win/bin/nspire-ld.
 * newlib 4.x registers __libc_fini_array from a constructor, and that calls
 * _fini, which the Ndless runtime does not define (its crt0 runs C++
 * destructors itself through __cpp_fini).  Debian's newlib 3.3 build never
 * pulled that path in.  An empty weak _fini keeps the link working without
 * changing what runs: the Ndless loader never calls exit(). */
	.text
	.arm
	.weak _fini
	.type _fini, %function
_fini:
	bx lr
