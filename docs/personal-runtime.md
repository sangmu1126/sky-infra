# 개인 Sky 일시 중지와 복구

개인 서울 리전의 기존 Terraform S3 backend와 운영 변수 파일을 준비한 로컬 checkout에서 실행한다. `default` 이외의 같은 계정 프로필을 사용하려면 `--profile`을 지정한다.

```sh
python3 scripts/sky_runtime.py check --mode maintenance
python3 scripts/sky_runtime.py pause
python3 scripts/sky_runtime.py resume
```

`pause`는 기존 CloudFront 배포를 비공개 S3 점검 페이지로 전환한다. 점검 페이지 응답과 API·outbox 태스크 0개를 확인한 뒤 VPC Origin과 ALB를 제거한다. RDS 두 대와 관리 EC2를 중지하고 DB, EBS, 사용자 풀, 배포 이미지, 기존 앱 주소를 보존한다.

`resume`은 RDS 두 대가 사용 가능해지고 관리 EC2가 실행될 때까지 기다린다. 저장한 Terraform 계획으로 ALB와 VPC Origin을 복구하고, 기존 ECS 태스크 정의로 API·outbox를 시작한다. 마지막으로 기존 주소의 `/ready` 응답을 확인한다. CloudFront 변경 전파에 시간이 걸릴 수 있다.

운영 명령은 허용된 리소스와 변경 유형만 적용한다. 전환 모드는 로컬 `terraform/envs/personal/sky-runtime.auto.tfvars.json`에 기록된다. 다른 checkout에서 개인 환경을 적용할 때는 이 파일도 가져온다. 중간 실패 시 같은 명령을 재실행해 저장된 모드에서 이어갈 수 있다.

RDS는 최대 7일 중지되며 이후 AWS가 자동으로 시작한다. 중지 중에도 DB·EBS 저장 공간과 보존된 이미지·시크릿 비용이 남는다.
