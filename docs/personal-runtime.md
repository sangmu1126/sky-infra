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

## RDS 장기 보관

`parked` 상태에서 두 DB의 최신 수동 암호화 스냅샷을 만든다. 이름은 `sky-personal-state-archive-YYYYMMDD`, `sky-personal-workload-pool-archive-YYYYMMDD`로 맞추고 `sky:purpose=personal-runtime-archive` 태그를 붙인다. DB가 모두 `available`이고 앱 태스크가 0개인 상태에서 다음을 실행한다.

```sh
python3 scripts/sky_runtime.py archive-databases --archive-date YYYYMMDD
```

명령은 두 스냅샷의 상태·소유 계정·원본 DB ID를 먼저 검증한다. 로컬 `sky-database-archive.json`에 스냅샷과 네트워크 설정을 저장하고 `sky-database-archive.auto.tfvars.json`으로 일반 Terraform 적용의 DB 재생성을 막은 뒤, 기존 인스턴스와 자동 백업을 삭제한다. 두 파일은 개인 Terraform backend 설정과 함께 보관한다. 장기 보관 중에는 수동 스냅샷 저장 비용이 남는다.

`check-archive-restore`로 복구 계획만 확인할 수 있다. `resume`은 같은 스냅샷으로 두 DB를 복원하고, 삭제 보호, 관리 자격증명, 네트워크와 접속 주소를 확인한 뒤 일반 재가동을 진행한다. RDS 고유 리소스 ID와 RDS 관리 마스터 시크릿은 복원 시 갱신되므로, 별도 워크로드 빌드 소비자를 활성화할 때에는 새 풀 등록 출력과 IAM 바인딩을 검토한다.
