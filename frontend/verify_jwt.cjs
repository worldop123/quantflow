// 验证 JWT 是否能被 jose 验证(模拟 middleware 逻辑)
const { jwtVerify } = require('jose');

const secret = process.env.AUTH_JWT_SECRET;
const token = process.argv[2];

if (!secret) {
  console.log('FAIL: AUTH_JWT_SECRET 未设置');
  process.exit(1);
}
if (!token) {
  console.log('FAIL: token 参数未提供');
  process.exit(1);
}

console.log('secret len:', secret.length);
console.log('token len:', token.length);
console.log('token first 50:', token.substring(0, 50));

jwtVerify(token, new TextEncoder().encode(secret), { algorithms: ['HS256'] })
  .then(({ payload }) => {
    console.log('OK: payload=', JSON.stringify(payload));
    console.log('role:', payload.role);
    console.log('exp:', new Date(payload.exp * 1000).toISOString());
    console.log('iat:', new Date(payload.iat * 1000).toISOString());
  })
  .catch(e => {
    console.log('FAIL:', e.code || 'unknown', e.message);
  });
